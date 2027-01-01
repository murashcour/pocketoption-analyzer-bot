#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
manual_manager.py: Советник и менеджер ручной торговли с поддержкой адаптивной лестницы x1.3.
Manual trading advisor and martingale manager tracking closed trades and computing adaptive bets.

[Arena.ai Agent / Патч: Двунаправленная лестница]:
  - RU: Реализация двунаправленной адаптивной лестницы d'Alembert x1.3 до 13 шагов
        (откат на 1 шаг при WIN, подъем на 1 шаг при LOSS, сброс серии только при совокупном PnL > 0);
        синхронизация состояния адаптива с hud_manual.json.
  - EN: Bidirectional adaptive d'Alembert x1.3 ladder scaling up to 13 steps
        (rollback 1 step on WIN, advance 1 step on LOSS, reset only on cumulative series PnL > 0);
        synchronized adaptive ladder parameters with hud_manual.json.
[DeepSeek / Исходный код: PATCH_065, PATCH_066, PATCH_069, PATCH_070, PATCH_102]:
  - RU: Мониторинг closed_deals брокера, расчет целевого профита (+10%) и стоп-лосса (-35%), ANSI карточка.
  - EN: Broker closed_deals live stream listener, +10% target & -35% stop-loss enforcement, ANSI HUD card.
"""
import asyncio
import json
import os
import time
from pathlib import Path
from BinaryOptionsToolsV2 import PocketOptionAsync

# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Параметры лестницы]
# RU: Конфигурация ставок, мультипликаторов и целевых лимитов.
# EN: Bet scaling settings, multipliers, and session risk thresholds.
# =====================================================================
FIRST_BET = 1.0
MULTIPLIER = 2.3
MAX_STEPS = int(os.getenv("MM_MAX_STEPS", "5"))

ADAPTIVE = os.getenv("MM_ADAPTIVE", "1") == "1"
ADAPTIVE_MULT = float(os.getenv("MM_ADAPTIVE_MULT", "1.3"))
ADAPTIVE_MAX_STEPS = int(os.getenv("MM_ADAPTIVE_MAX", "13"))
ADAPTIVE_THRESHOLD = float(os.getenv("MM_ADAPTIVE_THRESHOLD", "0.01"))
START_BET = float(os.getenv("MM_START_BET", "1.0"))

if ADAPTIVE:
    FIRST_BET = START_BET
    MULTIPLIER = ADAPTIVE_MULT
    MAX_STEPS = ADAPTIVE_MAX_STEPS

PAYOUT = 0.92
TARGET_PCT = 10.0
STOP_LOSS_PCT = 35.0
SSID_FILE = os.path.expanduser("~/.po_ssid")
MODE = os.getenv("MM_MODE", "advisor").strip().lower()
HUD_MANUAL_JSON = Path("hud_manager.json")


# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Адаптивный трекер]
# RU: Основной класс ручного менеджера: отслеживание баланса и сделок.
# EN: Core manual manager class: balance tracking and deal reconciliation.
# =====================================================================
class ManualManager:
    def __init__(self, ssid):
        self.ssid = ssid
        self.start_balance = 0.0
        self.current_balance = 0.0
        self.current_step = 1
        self.wins = 0
        self.losses = 0
        self.seen_ids = set()
        self.stopped = False
        self.steps = []

        # [Arena.ai Agent / Состояние лестницы x1.3]
        self.cur_bet = START_BET
        self.cur_step = 1
        self.series_pnl = 0.0

        self.start_ts = 0.0
        self.series_wins = 0
        self.series_losses = 0
        self.wins_by_attempt = {i: 0 for i in range(1, 8)}
        self.last_deal = None
        self.started_wall = 0.0
        self.last_hud_write = 0.0

        cumulative_loss = 0.0
        for i in range(MAX_STEPS):
            bet = round(FIRST_BET * (MULTIPLIER ** i), 2)
            self.steps.append({
                "step": i + 1,
                "bet": bet,
                "loss": -cumulative_loss if i > 0 else 0,
                "profit": round(bet * PAYOUT - cumulative_loss, 2)
            })
            cumulative_loss += bet

    async def get_balance(self, client):
        try:
            return float(await client.balance())
        except Exception:
            return None

    # =====================================================================
    # [DeepSeek / Исходный код: Отображение таблицы и карточки HUD]
    # RU: Отрисовка таблицы мартингейла и консольного HUD советника.
    # EN: Render martingale progression table and console advisor HUD card.
    # =====================================================================
    def print_table(self):
        print("\n" + "=" * 55)
        print(f"📊 ТАБЛИЦА МАРТИНГЕЙЛА (x{MULTIPLIER}, payout {PAYOUT*100}%)")
        print("=" * 55)
        print(f"{'Шаг':<5} | {'Ставка':<10} | {'Затраты':<10} | {'Профит (если WIN)':<15}")
        print("-" * 55)
        cum = 0
        for s in self.steps:
            print(f"{s['step']:<5} | ${s['bet']:<9.2f} | ${cum:<9.2f} | +${s['profit']:<14.2f}")
            cum += s['bet']
        print("=" * 55 + "\n")

    @staticmethod
    def _dw(s: str) -> int:
        import unicodedata
        w = 0
        for ch in s:
            if unicodedata.east_asian_width(ch) in ("W", "F") or ord(ch) > 0x1F000:
                w += 2
            else:
                w += 1
        return w

    def _line(self, content: str, W: int = 46) -> str:
        import re
        clean = re.sub(r"\033\[[0-9;]*m", "", content)
        pad = max(0, W - self._dw(clean))
        padding = " " * pad
        return f"║ {content}{padding} ║"

    # =====================================================================
    # [DeepSeek / Исходный код] + [Arena.ai Agent / Синхронизация адаптива]
    # RU: Сохранение состояния советника в hud_manual.json.
    # EN: Export advisor state and adaptive fields to hud_manual.json.
    # =====================================================================
    def _write_hud(self):
        now = time.time()
        if self.started_wall <= 0:
            self.started_wall = now
        up = int(now - self.started_wall)
        uh, um = divmod(up // 60, 60)
        up_str = f"{uh}ч {um}м" if uh > 0 else f"{um}м"
        ts = self.series_wins + self.series_losses
        tt = self.wins + self.losses
        wr_s = (self.series_wins / ts * 100.0) if ts > 0 else 0.0
        wr_t = (self.wins / tt * 100.0) if tt > 0 else 0.0
        pnl = self.current_balance - self.start_balance if self.start_balance > 0 else 0.0
        ref = self.start_balance if self.start_balance > 0 else 0.0
        dd_th = ref * (1 - STOP_LOSS_PCT / 100.0)
        dd_p = max(0.0, (1 - self.current_balance / ref) * 100.0) if ref > 0 else 0.0
        try:
            st_local = time.strftime("%d.%m %H:%M", time.localtime(self.started_wall)) if self.started_wall > 0 else "-"
        except Exception:
            st_local = "-"
        mode_label = "advisor" if MODE == "advisor" else "manual"
        data = {
            "timestamp": now,
            "title": f"🎯 MANUAL MANAGER [{mode_label}]",
            "pnl": round(pnl, 2),
            "start_time_str": st_local,
            "start_tz_str": "МСК",
            "uptime_str": up_str,
            "start_balance": round(self.start_balance, 2),
            "double_mode": False,
            "wr_series": round(wr_s, 1),
            "wr_trades": round(wr_t, 1),
            "total_series": ts,
            "total_wins": self.series_wins,
            "total_losses": self.series_losses,
            "total_trades": tt,
            "win_trades": self.wins,
            "loss_trades": self.losses,
            "ties": 0,
            "balance": round(self.current_balance, 2),
            "ref_balance": round(ref, 2),
            "drawdown_threshold": round(dd_th, 2),
            "drawdown_pct": round(dd_p, 1),
            "next_ref": round(ref * 1.10, 2),
            "total_skips": 0,
            "total_pair_changes": 0,
            "wins_by_attempt": {str(k): v for k, v in self.wins_by_attempt.items()},
            "strategy": mode_label,
            "adaptive_step": self.current_step,
            "adaptive_bet": self.get_bet(),
            "adaptive_series_pnl": round(self.series_pnl, 2),
        }
        try:
            HUD_MANUAL_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"⚠️ hud_manual.json: {e}")

    def _print_card(self):
        W = 46
        now = time.time()
        if self.started_wall <= 0:
            self.started_wall = now
        up = int(now - self.started_wall)
        uh, um = divmod(up // 60, 60)
        up_str = f"{uh}ч {um}м" if uh > 0 else f"{um}м"
        ts = self.series_wins + self.series_losses
        tt = self.wins + self.losses
        wr_s = (self.series_wins / ts * 100.0) if ts > 0 else 0.0
        wr_t = (self.wins / tt * 100.0) if tt > 0 else 0.0
        pnl = self.current_balance - self.start_balance if self.start_balance > 0 else 0.0
        cum = sum(s["bet"] for s in self.steps[:self.current_step - 1])
        if self.current_step <= len(self.steps):
            profit_at_win = self.steps[self.current_step - 1]["profit"]
        else:
            profit_at_win = round(self.get_bet() * PAYOUT - cum, 2)
        mode_label = "advisor" if MODE == "advisor" else "manual"
        sep = "╠" + "═" * (W + 2) + "╣"
        top = "╔" + "═" * (W + 2) + "╗"
        bot = "╚" + "═" * (W + 2) + "╝"
        lines = [
            top,
            self._line(f"🎯 MANUAL MANAGER [{mode_label}]", W),
            self._line(f"Работает:    {up_str}", W),
            sep,
            self._line(f"Шаг:         {self.current_step} / {MAX_STEPS}", W),
            self._line(f"Ставка:      ${self.get_bet():.2f}", W),
            self._line(f"Затраты:     ${cum:.2f}", W),
            self._line(f"Профит:      +${profit_at_win:.2f} (если WIN)", W),
            sep,
            self._line(f"WR (серии):  {wr_s:5.1f}%  ✅ {self.series_wins} / ❌ {self.series_losses}", W),
            self._line(f"WR (сделки): {wr_t:5.1f}%  ✅ {self.wins} / ❌ {self.losses}", W),
            sep,
            self._line(f"Баланс:      ${self.current_balance:.2f}", W),
            self._line(f"PnL:         {pnl:+.2f}", W),
            self._line(f"Цель:        +{TARGET_PCT}% (${self.start_balance * TARGET_PCT / 100:.2f})", W),
            self._line(f"Стоп:        -{STOP_LOSS_PCT}% (${self.start_balance * STOP_LOSS_PCT / 100:.2f})", W),
            sep,
        ]
        if self.last_deal:
            ld = self.last_deal
            pr = ld.get("profit", 0)
            sign = "✅" if pr > 0 else ("⚪" if pr == 0 else "❌")
            asset = ld.get("asset", "?")
            lines.append(self._line(f"Последняя:   {asset} {sign} ${pr:+.2f}", W))
        else:
            lines.append(self._line("Последняя:   —", W))
        lines.append(self._line("Статус:      Жду сделку", W))
        lines.append(bot)
        print("\n".join(lines))

    def get_bet(self):
        if ADAPTIVE:
            return round(self.cur_bet, 2)
        if self.current_step <= MAX_STEPS:
            return self.steps[self.current_step - 1]["bet"]
        return self.steps[-1]["bet"]

    # =====================================================================
    # [DeepSeek / Исходный код] + [Arena.ai Agent / Обработка двунаправленной лестницы]
    # RU: Основной цикл мониторинга закрытых сделок и пересчета шагов лестницы.
    # EN: Core deal monitoring loop executing bidirectional ladder step transitions.
    # =====================================================================
    async def run(self):
        async with PocketOptionAsync(ssid=self.ssid) as client:
            for _ in range(10):
                bal = await self.get_balance(client)
                if bal:
                    self.start_balance = self.current_balance = bal
                    break
                await asyncio.sleep(2)

            self.start_ts = time.time()
            self.started_wall = time.time()
            try:
                _existing = await client.closed_deals()
                for _d in _existing:
                    if _d.get("id"):
                        self.seen_ids.add(_d.get("id"))
                print(f"📚 Проигнорировано старых сделок: {len(self.seen_ids)}")
            except Exception as _e:
                print(f"⚠️ Не удалось загрузить старые сделки: {_e}")

            self.print_table()
            print(f"💰 Баланс: ${self.start_balance:.2f}")
            print(f"🎯 Цель: +{TARGET_PCT}% (${self.start_balance * TARGET_PCT / 100:.2f})")
            print(f"🛑 Стоп: -{STOP_LOSS_PCT}% (${self.start_balance * STOP_LOSS_PCT / 100:.2f})\n")

            print(f"🎯 СТАВКА: ${self.get_bet():.2f} (Шаг 1/{MAX_STEPS})")
            print("⏳ Жду закрытия сделок... (открывай вручную в PocketOption)")
            self._print_card()
            self._write_hud()

            while not self.stopped:
                try:
                    closed = await client.closed_deals()
                    new_deals = [d for d in closed if d.get("id") not in self.seen_ids]
                    for d in new_deals:
                        self.seen_ids.add(d.get("id"))
                    new_deals.sort(key=lambda x: x.get("closeTimestamp", 0))

                    for d in new_deals:
                        try:
                            open_ts = float(d.get("openTimestamp", 0))
                        except (ValueError, TypeError):
                            open_ts = 0.0
                        if open_ts < self.start_ts:
                            continue
                        asset = d.get("asset", "")
                        profit_str = str(d.get("profit", "0")).replace("+", "").replace(",", ".")
                        try:
                            profit = float(profit_str)
                        except Exception:
                            continue

                        if profit == 0:
                            print(f"\n⚪ {asset}: возврат. Ставка та же: ${self.get_bet():.2f}")
                            self.last_deal = {"asset": asset, "profit": 0.0}
                            self._print_card()
                            self._write_hud()
                            continue

                        # -------------------------------------------------------------
                        # [Arena.ai Agent / Патч 2: Двунаправленный шаг при победе]
                        # RU: При WIN — откат на 1 шаг назад; сброс в шаг 1 только при PnL > 0.
                        # EN: On WIN — rollback 1 step; reset to step 1 only when PnL > 0.
                        # -------------------------------------------------------------
                        if profit > 0:
                            self.wins += 1
                            prev_step = self.current_step
                            self.series_wins += 1
                            self.wins_by_attempt[prev_step] = self.wins_by_attempt.get(prev_step, 0) + 1
                            if ADAPTIVE:
                                self.series_pnl += profit
                                if self.series_pnl >= ADAPTIVE_THRESHOLD:
                                    print(f"\n🏆 WIN {asset}: +${profit:.2f}. Серия завершена в ПЛЮС (PnL: +${self.series_pnl:.2f})!")
                                    self.cur_bet = START_BET
                                    self.cur_step = 1
                                    self.series_pnl = 0.0
                                    self.current_step = 1
                                else:
                                    self.cur_step = max(1, self.cur_step - 1)
                                    self.cur_bet = round(START_BET * (ADAPTIVE_MULT ** (self.cur_step - 1)), 2)
                                    self.current_step = self.cur_step
                                    print(f"\n✅ WIN {asset}: +${profit:.2f}. Откат на шаг {self.current_step} (ставка ${self.cur_bet:.2f}, PnL серии: ${self.series_pnl:+.2f})")
                            else:
                                self.current_step = 1
                                print(f"\n✅ WIN {asset}: +${profit:.2f}. Серия окончена.")

                            print(f"🎯 Следующая ставка: ${self.get_bet():.2f} (Шаг {self.current_step}/{MAX_STEPS})")
                            self.last_deal = {"asset": asset, "profit": profit}
                            self._print_card()
                            self._write_hud()

                        # -------------------------------------------------------------
                        # [Arena.ai Agent / Патч 2: Двунаправленный шаг при поражении]
                        # RU: При LOSS — подъем на 1 шаг вперед до MAX_STEPS.
                        # EN: On LOSS — advance 1 step up to MAX_STEPS boundary.
                        # -------------------------------------------------------------
                        else:
                            self.losses += 1
                            if ADAPTIVE:
                                loss_val = abs(profit) if profit else self.get_bet()
                                self.series_pnl -= loss_val
                                self.cur_step += 1
                                if self.cur_step > MAX_STEPS:
                                    self.series_losses += 1
                                    print(f"\n💀 LOSS {asset}: -${loss_val:.2f}. СТЕК ПРЕВЫСИЛ {MAX_STEPS}! СЕРИЯ ПРОИГРАНА (PnL: -${abs(self.series_pnl):.2f}).")
                                    self.cur_step = 1
                                    self.cur_bet = START_BET
                                    self.current_step = 1
                                    self.series_pnl = 0.0
                                    print(f"🎯 Новая серия. Ставка: ${self.get_bet():.2f} (Шаг 1/{MAX_STEPS})")
                                else:
                                    self.cur_bet = round(START_BET * (ADAPTIVE_MULT ** (self.cur_step - 1)), 2)
                                    self.current_step = self.cur_step
                                    print(f"\n❌ LOSS {asset}: -${loss_val:.2f}. Подъём на шаг {self.current_step} (ставка ${self.cur_bet:.2f}, PnL серии: ${self.series_pnl:+.2f})")
                                    print(f"🎯 СТАВКА: ${self.get_bet():.2f} (Шаг {self.current_step}/{MAX_STEPS})")
                            else:
                                if self.current_step < MAX_STEPS:
                                    self.current_step += 1
                                    print(f"\n❌ LOSS {asset}: -${abs(profit):.2f}. Переход на шаг {self.current_step}.")
                                    print(f"🎯 СТАВКА: ${self.get_bet():.2f} (Шаг {self.current_step}/{MAX_STEPS})")
                                else:
                                    self.series_losses += 1
                                    self.current_step = 1
                                    print(f"\n💀 LOSS {asset}: -${abs(profit):.2f}. СЕРИЯ ПРОИГРАНА.")
                                    print(f"🎯 Новая серия. Ставка: ${self.get_bet():.2f} (Шаг 1/{MAX_STEPS})")
                            self.last_deal = {"asset": asset, "profit": profit}
                            self._print_card()
                            self._write_hud()

                    if len(new_deals) > 0:
                        bal = await self.get_balance(client)
                        if bal:
                            self.current_balance = bal
                            pnl = self.current_balance - self.start_balance
                            pnl_pct = (pnl / self.start_balance) * 100 if self.start_balance > 0 else 0

                            if pnl_pct >= TARGET_PCT:
                                print(f"\n🎯 ЦЕЛЬ ДОСТИГНУТА! PnL: {pnl_pct:+.2f}%. СТОП.")
                                self.stopped = True
                                break
                            if pnl_pct <= -STOP_LOSS_PCT:
                                print(f"\n🛑 СТОП-ЛОСС! PnL: {pnl_pct:+.2f}%. ОСТАНОВИСЬ.")
                                self.stopped = True
                                break

                    if time.time() - self.last_hud_write > 15:
                        self._write_hud()
                        self.last_hud_write = time.time()
                    await asyncio.sleep(3)
                except Exception as e:
                    print(f"⚠️ Ошибка: {e}")
                    await asyncio.sleep(5)


# =====================================================================
# [DeepSeek / Исходный код: Точка входа manual_manager]
# RU: Чтение SSID и запуск асинхронного цикла ручного менеджера.
# EN: Load SSID token and run asynchronous manual manager loop.
# =====================================================================
async def main():
    ssid = os.getenv("PO_SSID", "").strip()
    if not ssid and os.path.exists(SSID_FILE):
        with open(SSID_FILE) as f:
            ssid = f.read().strip()
    if not ssid:
        print("❌ SSID не найден")
        return
    await ManualManager(ssid).run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n⏹ Остановлено")
