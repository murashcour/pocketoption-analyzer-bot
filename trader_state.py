# TURNOVER_ACCUM_v1
# TRADER_STATE_FIX_V2
# -*- coding: utf-8 -*-
"""
trader_state.py: Управление состоянием торговой сессии, счётчиками винрейта и статистикой.
Trader state tracking, session winrate counters, closed deals auditing, and adaptive ladder step state.

[Arena.ai Agent / Рефакторинг]:
  - RU: Выделение класса TraderState; интеграция состояния адаптивной лестницы x1.3;
        исправление сброса start_timestamp и безопасные методы mark_bad_pair / is_bad_pair.
  - EN: Modular extraction of TraderState; persistent adaptive x1.3 ladder state tracking;
        fixed start_timestamp crash and implemented safe mark_bad_pair / is_bad_pair routines.
[DeepSeek / Исходный код]:
  - RU: Учёт серий (победы/поражения), попыток 1..4, closed_deals парсер, ротация пар при пропусках.
  - EN: Series win/loss tracking, attempt counters, closed_deals session parser, skip streak limits.
"""
import asyncio
import time
from datetime import datetime
from typing import List, Optional

from config_manager import CFG, logger


class TraderState:
    """RU: Состояние торговой сессии и статистика. / EN: Trading session state and performance counters."""

    # =====================================================================
    # [DeepSeek / Исходный код] + [Arena.ai Agent / Адаптивная лестница]
    # RU: Инициализация счетчиков сделок, серий, фильтров плохих пар и адаптивной лестницы.
    # EN: Initialize series/trade counters, bad pairs registry, and adaptive geometric ladder state.
    # =====================================================================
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
        # [TRADER_STATE_FIX_V2] накопительный оборот и лимит (0 = без лимита)
        self.turnover = 0.0
        self.session_deal_ids = set()
        self.turnover_limit = float(CFG.get("turnover_limit", 0.0) or 0.0)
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

        # [Arena.ai Agent / Патч: Лестница x1.3]
        # RU: Поля адаптивной геометрической лестницы x1.3, сохраняемые между вызовами.
        # EN: Persistent adaptive geometric x1.3 ladder state fields retained across deals.
        self.adaptive_step: int = 1
        self.adaptive_bet: float = float(CFG.get("geometric_start_bet", 1.0))
        self.adaptive_series_pnl: float = 0.0
        self.adaptive_series_trades: int = 0

        # [Arena.ai Agent / Защитные счетчики рисков]
        # RU: Счетчики минусов для принудительной ротации пар (2 минуса) и глобальной паузы (4 минуса).
        # EN: Consecutive loss tracking counters for asset rotation and global pause.
        self.pair_consecutive_losses: dict = {}
        self.global_consecutive_losses: int = 0

    # =====================================================================
    # [Arena.ai Agent / Патч: Защита от сбоев]
    # RU: Временная блокировка проблемных пар (NO_DATA / сбои котировок).
    # EN: Temporary cooldown for problematic assets (e.g. on NO_DATA / feed errors).
    # =====================================================================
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

    # =====================================================================
    # [DeepSeek / Исходный код]
    # RU: Управление текущей парой и циклическая ротация по списку.
    # EN: Current asset index management and circular list rotation.
    # =====================================================================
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
        """RU: Установка текущей пары с сохранением прогресса серии (Шаг, PnL, ставка)."""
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

    def add_turnover(self, amount: float):
        """[TRADER_STATE_FIX_V2] Учёт оборота: сумма ставок за сессию."""
        try:
            self.turnover += float(amount)
        except Exception:
            pass

    def turnover_limit_reached(self) -> bool:
        return self.turnover_limit > 0 and self.turnover >= self.turnover_limit

    def record_trade(self, is_win, attempt: int = 1, is_tie: bool = False, pair: Optional[str] = None, stake: Optional[float] = None):
        # [TRADER_STATE_FIX_V2] если передан stake, учитываем оборот и здесь
        if stake is not None:
            self.add_turnover(stake)
        self.total_trades += 1
        target_p = pair or self.current_pair()
        if is_tie:
            self.ties += 1
            # Возврат (ничья) не считается ни убытком, ни победой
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

    # =====================================================================
    # [DeepSeek / Исходный код: PATCH_009 / 018 / 021]
    # RU: Синхронизация статистики с историей закрытых сделок брокера (closed_deals).
    # EN: Synchronize session metrics with broker's server-side closed_deals stream.
    # =====================================================================
    async def update_trade_stats_from_closed(self, client):
        try:
            start_t = time.time()
            try:
                closed = await asyncio.wait_for(client.closed_deals(), timeout=5.0)
            except asyncio.TimeoutError:
                logger.warning("update_trade_stats_from_closed: таймаут 5с")
                return

            if not closed:
                return

            if self.start_timestamp <= 0:
                self.start_timestamp = time.time()

            # RU: Не подтягивать старые сделки, если текущая сессия еще не открыла ни одной сделки
            # EN: Do not pull past broker deals if current session hasn't opened any trades yet
            if self.total_series == 0 and not self.trade_ids:
                return

            # [TURNOVER_ACCUM_v1] Накопительный оборот по уникальным закрытым сделкам
            if not hasattr(self, "session_deal_ids") or self.session_deal_ids is None:
                self.session_deal_ids = set()
            if not hasattr(self, "turnover"):
                self.turnover = 0.0
            # [TURNOVER_SCOPE_FIX_v1] Считать только сделки текущей сессии (id в self.trade_ids)
            _session_ids = set(self.trade_ids) if getattr(self, "trade_ids", None) else set()
            for _d in closed:
                _id = _d.get("id")
                if not _id or _id in self.session_deal_ids:
                    continue
                if _session_ids and _id not in _session_ids:
                    continue
                self.session_deal_ids.add(_id)
                _amt_raw = _d.get("amount", _d.get("amountUSD", 0))
                try:
                    _amt = float(str(_amt_raw).replace(",", "."))
                except (ValueError, TypeError):
                    _amt = 0.0
                self.turnover += _amt

            if self.trade_ids:
                recent = [d for d in closed if d.get("id") in self.trade_ids]
            else:
                recent = [d for d in closed if d.get("openTimestamp", 0) >= self.start_timestamp]

            now = time.time()
            # Задача 5: снизить частоту детального лога PATCH_021 (не чаще раз в 60 сек)
            last_p21 = getattr(self, "_last_patch021_log_time", 0.0)
            if recent and (now - last_p21 >= 60.0):
                self._last_patch021_log_time = now
                logger.info(f"PATCH_021: start={self.start_timestamp:.0f}, open[0]={recent[0].get('openTimestamp')}, recent={len(recent)}")

            if not recent:
                return

            # [TRADER_STATE_FIX_V2] НЕ перезаписываем накопительные счётчики сессии:
            # broker closed_deals() отдаёт максимум 1000 последних сделок.
            # Считаем локальный аудит по окну recent только для лога.
            recent_wins = 0
            recent_losses = 0
            recent_ties = 0

            for d in recent:
                if time.time() - start_t > 5.0:
                    logger.warning("update_trade_stats_from_closed: таймаут 5с")
                    break
                profit_str = str(d.get("profit", "0")).replace("+", "").replace(",", ".")
                try:
                    profit = float(profit_str)
                except (ValueError, TypeError):
                    continue
                if profit > 0:
                    recent_wins += 1
                elif profit < 0:
                    recent_losses += 1
                else:
                    recent_ties += 1

            recent_total = recent_wins + recent_losses + recent_ties
            _denom = recent_wins + recent_losses
            _trade_wr = (recent_wins / _denom * 100) if _denom > 0 else 0.0

            last_summary = getattr(self, "_last_summary_log_time", 0.0)
            last_cnt = getattr(self, "_last_logged_trades_cnt", -1)
            cum_total = self.total_trades
            if (now - last_summary >= 60.0) or (cum_total != last_cnt):
                self._last_summary_log_time = now
                self._last_logged_trades_cnt = cum_total
                _cum_denom = self.win_trades + self.loss_trades
                _cum_wr = (self.win_trades / _cum_denom * 100) if _cum_denom > 0 else 0.0
                logger.info(
                    f"📊 Статистика за сессию (накопительно): {cum_total} "
                    f"(✅ {self.win_trades} / ❌ {self.loss_trades} / ⚪ {self.ties}) "
                    f"| WR {_cum_wr:.1f}% | turnover=${self.turnover:.2f} "
                    f"| recent_window={recent_total} "
                    f"({recent_wins}W/{recent_losses}L/{recent_ties}T) | closed={len(closed)}"
                )
        except Exception as e:
            logger.debug(f"Ошибка update_trade_stats_from_closed: {e}")

    async def update_trade_stats_on_stop(self, client, start_time: float):
        await self.update_trade_stats_from_closed(client)

    # =====================================================================
    # [DeepSeek / Исходный код] + [Arena.ai Agent / Динамическая ротация]
    # RU: Реакция на исход серии и пропуск (on_win, on_loss, on_skip).
    # EN: Series event handlers and skip limit triggers (on_win, on_loss, on_skip).
    # =====================================================================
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
