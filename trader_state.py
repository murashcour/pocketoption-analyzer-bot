# -*- coding: utf-8 -*-
"""
trader_state.py: Управление состоянием торговой сессии, счётчиками винрейта и статистикой.
Trader state tracking, session winrate counters, closed deals auditing, and adaptive ladder step state.
"""
import time
from datetime import datetime
from typing import List, Optional

from config_manager import CFG, logger


class TraderState:
    """RU: Состояние торговой сессии и статистика. / EN: Trading session state and performance counters."""

    def __init__(self, pairs: List[str]):
        self.pairs = pairs
        self.current_idx = 0
        self.skip_streak = 0
        self.current_payout: Optional[float] = None

        self.total_series = 0
        self.total_wins = 0
        self.total_losses = 0
        self.total_skips = 0
        self.total_pair_changes = 0

        self.total_trades = 0
        self.win_trades = 0
        self.loss_trades = 0
        self.ties = 0

        self.max_steps: int = int(CFG.get("adaptive_max_steps", CFG.get("geometric_max_steps", CFG.get("martingale_steps_count", 13))))
        self.wins_by_attempt = {i: 0 for i in range(1, self.max_steps + 1)}
        self.start_timestamp = 0.0
        self.start_balance = 0.0

        self.last_series_won: Optional[bool] = None
        self.skip_limit: int = CFG.get("skip_before_change_minus", 2)
        self.last_signal: Optional[str] = None

        self.bad_pairs = {}
        self.pair_stats = {}
        self.hour_stats = {}
        self.last_delta = 0.0

        self.trade_ids = []
        self.last_steps = []
        self.double_mode_active = False
        self.double_pnl_start = 0.0
        self.max_trades = CFG.get("max_trades_count", 100) if CFG.get("max_trades_enabled", False) else None
        self.strategy_mode = CFG.get("strategy_mode", "FlipCore")

        self.adaptive_step: int = 1
        self.adaptive_bet: float = float(CFG.get("geometric_start_bet", 1.0))
        self.adaptive_series_pnl: float = 0.0
        self.adaptive_series_trades: int = 0

        self.pair_consecutive_losses: dict = {}
        self.global_consecutive_losses: int = 0

    def mark_bad_pair(self, pair: str, minutes: int = 10):
        expire = time.time() + minutes * 60
        self.bad_pairs[pair] = expire
        logger.warning(f"🚫 Пара {pair} помечена как плохая на {minutes} мин")

    def is_bad_pair(self, pair: str) -> bool:
        expire = self.bad_pairs.get(pair, 0)
        if expire > time.time():
            return True
        if pair in self.bad_pairs:
            del self.bad_pairs[pair]
        return False

    def current_pair(self) -> str:
        return self.pairs[self.current_idx] if self.pairs else "EURUSD_otc"

    def change_pair(self, reason: str):
        if not self.pairs:
            return
        old = self.current_pair()
        self.current_idx = (self.current_idx + 1) % len(self.pairs)
        self.total_pair_changes += 1
        self.skip_streak = 0
        self.current_payout = None
        self.skip_limit = CFG.get("skip_before_change_minus", 2)
        logger.info(
            f"🔄 Смена пары ({reason}): {old} → {self.current_pair()} "
            f"| лимит пропусков: {self.skip_limit}"
        )

    def set_current_pair(self, pair: str, reason: str = ""):
        if not pair:
            return
        if not self.pairs:
            self.pairs = [pair]
        elif pair not in self.pairs:
            self.pairs.append(pair)
        old = self.current_pair()
        self.current_idx = self.pairs.index(pair)
        self.skip_streak = 0
        self.current_payout = None
        if old != pair:
            self.total_pair_changes += 1
            logger.info(f"🔄 Переключение на пару ({reason or 'сигнал'}): {old} → {pair}")

    def update_pairs(self, new_pairs: List[str]):
        if not new_pairs:
            logger.warning("⚠️ Новый список пар пустой — оставляю старый")
            return
        old_pair = self.current_pair() if self.pairs else None
        old_count = len(self.pairs)
        self.pairs = new_pairs
        if old_pair and old_pair in new_pairs:
            self.current_idx = new_pairs.index(old_pair)
            logger.info(f"📋 Список пар обновлён ({old_count} → {len(new_pairs)}), текущая {old_pair} сохранена")
        else:
            self.current_idx = 0
            self.current_payout = None
            logger.info(f"📋 Список пар обновлён ({old_count} → {len(new_pairs)}), переход на {self.current_pair()}")

    def _record_stats(self, is_win: bool):
        pair = self.current_pair()
        hour = datetime.now().hour
        if pair not in self.pair_stats:
            self.pair_stats[pair] = {"wins": 0, "losses": 0}
        if hour not in self.hour_stats:
            self.hour_stats[hour] = {"wins": 0, "losses": 0}
        if is_win:
            self.pair_stats[pair]["wins"] += 1
            self.hour_stats[hour]["wins"] += 1
        else:
            self.pair_stats[pair]["losses"] += 1
            self.hour_stats[hour]["losses"] += 1

    def record_trade(self, is_win, attempt: int = 1, is_tie: bool = False, pair: Optional[str] = None):
        self.total_trades += 1
        target_p = pair or self.current_pair()
        if is_tie:
            self.ties += 1
            return
        elif is_win:
            self.win_trades += 1
            self.wins_by_attempt[attempt] = self.wins_by_attempt.get(attempt, 0) + 1
            self.pair_consecutive_losses[target_p] = 0
            self.global_consecutive_losses = 0
        else:
            self.loss_trades += 1
            self.pair_consecutive_losses[target_p] = self.pair_consecutive_losses.get(target_p, 0) + 1
            self.global_consecutive_losses += 1

    async def update_trade_stats_from_closed(self, client):
        try:
            closed = await client.closed_deals()
            if not closed:
                logger.info("📊 Статистика: closed_deals пуст")
                return

            if self.start_timestamp <= 0:
                self.start_timestamp = time.time()

            if self.total_series == 0 and not self.trade_ids:
                return

            if self.trade_ids:
                recent = [d for d in closed if d.get("id") in self.trade_ids]
            else:
                recent = [d for d in closed if d.get("openTimestamp", 0) >= self.start_timestamp]

            if recent:
                logger.info(f"PATCH_021: start={self.start_timestamp:.0f}, open[0]={recent[0].get('openTimestamp')}, recent={len(recent)}")

            if not recent:
                return

            self.win_trades = 0
            self.loss_trades = 0
            self.ties = 0
            self.total_trades = 0

            for d in recent:
                profit_str = str(d.get("profit", "0")).replace("+", "").replace(",", ".")
                try:
                    profit = float(profit_str)
                except (ValueError, TypeError):
                    continue
                if profit > 0:
                    self.win_trades += 1
                elif profit < 0:
                    self.loss_trades += 1
                else:
                    self.ties += 1

            self.total_trades = self.win_trades + self.loss_trades + self.ties
            _denom = self.win_trades + self.loss_trades
            _trade_wr = (self.win_trades / _denom * 100) if _denom > 0 else 0.0
            logger.info(
                f"📊 Статистика за сессию: {self.total_trades} "
                f"(✅ {self.win_trades} / ❌ {self.loss_trades} / ⚪ {self.ties}) "
                f"| WR {_trade_wr:.1f}% | closed={len(closed)}, recent={len(recent)}"
            )
        except Exception as e:
            logger.debug(f"Ошибка update_trade_stats_from_closed: {e}")

    async def update_trade_stats_on_stop(self, client, start_time: float):
        await self.update_trade_stats_from_closed(client)

    def on_win(self):
        self._record_stats(True)
        self.skip_streak = 0
        self.total_wins += 1
        self.total_series += 1
        self.last_series_won = True
        self.global_consecutive_losses = 0
        self.skip_limit = CFG.get("skip_before_change_plus", 1)
        logger.info(f"✅ Плюс — лимит пропусков: {self.skip_limit}")

    def on_loss(self):
        self._record_stats(False)
        self.skip_streak = 0
        self.total_losses += 1
        self.total_series += 1
        self.last_series_won = False
        self.skip_limit = CFG.get("skip_before_change_minus", 1)
        logger.info(f"❌ Минус — лимит пропусков: {self.skip_limit}")

    def on_skip(self) -> str:
        self.skip_streak += 1
        self.total_skips += 1
        if self.skip_streak >= self.skip_limit:
            self.change_pair(f"{self.skip_streak} пропусков (лимит {self.skip_limit})")
            return "CHANGE_PAIR"
        logger.info(f"⏸ Пропуск {self.skip_streak}/{self.skip_limit} на паре")
        return "CONTINUE"

    def summary(self) -> str:
        wr = (self.total_wins / self.total_series * 100) if self.total_series else 0.0
        _denom = self.win_trades + self.loss_trades
        trade_wr = (self.win_trades / _denom * 100) if _denom > 0 else 0.0
        att_str = ", ".join(f"{k}:{self.wins_by_attempt.get(k, 0)}" for k in range(1, self.max_steps + 1))
        lines = [
            f"📊 ИТОГИ:",
            f"   Серий: {self.total_series} (✅ {self.total_wins} / ❌ {self.total_losses})",
            f"   Winrate (серии): {wr:.1f}%",
            f"   Сделок: {self.total_trades} (✅ {self.win_trades} / ❌ {self.loss_trades} / ⚪ {self.ties})",
            f"   Winrate (сделки): {trade_wr:.1f}%",
            f"   По попыткам: {att_str}",
            f"   Пропусков: {self.total_skips}",
            f"   Смен пар: {self.total_pair_changes}",
        ]
        return "\n".join(lines)
