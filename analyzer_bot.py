# -*- coding: utf-8 -*-
"""
analyzer_bot.py: PocketOption Analyzer Bot — Главный оркестратор и точка входа.
Main trading orchestrator, event loop coordinator, and CLI application entrypoint.

[Arena.ai Agent / Рефакторинг]:
  - RU: Масштабный рефакторинг монолита (~4046 строк -> ~829 строк);
        декомпозиция на 8 специализированных модулей с сохранением 100% обратной совместимости;
        исправление цикла SR_CCI при отсутствии сигналов (вызов state.on_skip() и ротация пар);
        подключение компактного двухуровневого интерактивного меню (settings_menu).
  - EN: Major modular decomposition of monolithic codebase (~4046 lines -> ~829 lines);
        structured into 8 distinct library modules preserving 100% backward compatibility;
        fixed SR_CCI zero-signal infinite loop via dynamic state.on_skip() rotation;
        integrated streamlined 2-level hierarchical settings menu (settings_menu).
[DeepSeek / Исходный код]:
  - RU: Торговый цикл Trader, реконнект WebSocket (10 попыток), ручной режим (run_manual_mode),
        ступенчатая сетка reference balance, расчет просадки депозита, периодический пересчет бэктеста.
  - EN: Trader session loop, 10-attempt WebSocket reconnect wrapper, manual interactive trade mode,
        geometric reference balance tiers, deposit drawdown guards, and 5-hour stats recalculation.
"""
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from BinaryOptionsToolsV2 import PocketOptionAsync, PocketOptionError

# =====================================================================
# [Arena.ai Agent / 100% Обратная совместимость]
# RU: Реэкспорт всех классов, функций и переменных для внешних скриптов:
#     analyzer_manual.py, build_classic_stats.py, pair_monitor.py, control.py.
# EN: Re-export all classes, functions, and symbols to ensure 100% backward
#     compatibility with external utilities and companion scripts.
# =====================================================================
from config_manager import (
    BASE_DIR,
    CFG,
    CONFIG_DEFAULT_FILE,
    CONFIG_FILE,
    DEFAULT_CONFIG,
    LOG_FILE,
    MENU_CATEGORIES,
    PAUSE_FLAG,
    SSID_FILE,
    STOP_FLAG,
    load_config,
    load_ssid,
    logger,
    reset_config,
    save_config,
    settings_menu,
    setup_logging,
    validate_ssid,
)
from candles import (
    candle_field,
    get_close,
    get_high,
    get_low,
    get_open,
    get_time,
)
from indicators import (
    adx,
    atr,
    calc_squeeze,
    calc_vwap,
    cci,
    ema,
    rsi,
    sma,
)
from news_filter import check_news_pause, fetch_news_calendar
from strategy_classic import (
    analyze_1m,
    check_sr_proximity,
    check_volatility,
    find_support_resistance,
    get_adaptive_expiration,
)
from strategy_sr_cci import full_analysis_sr_cci
from strategy_orchestrator import FLIP_CORE_AVAILABLE, full_analysis
from pairs_manager import (
    EXOTIC_BLACKLIST,
    _ensure_good_payout,
    _filter_pairs_by_stats,
    _load_pair_stats,
    _resolve_stats_file,
    check_payout,
    find_best_signal_batch,
    find_best_signal_sequential,
    get_pair_winrate,
    get_payout_range,
    load_currency_pairs,
    parse_payout,
    scan_single_candidate,
    update_pair_stats_and_history,
    update_pair_stats_if_needed,
    update_sr_cci_stats_if_needed,
)
from market_data import (
    get_last_candles_ok_ts,
    set_last_candles_ok_ts,
    _check_momentum,
    _safe_get_balance,
    _wait_candle_start,
    fetch_candles,
    get_current_price,
    get_current_price_from_forming_candle,
)
from trader_state import TraderState
from execution_engine import (
    StopChecker,
    _check_first_30s,
    _old_get_martingale_steps,
    _open_deal_raw,
    _open_step_1,
    _open_step_2,
    _open_step_3,
    _open_step_4,
    _open_step_5,
    _open_step_6,
    _open_step_7,
    _open_step_analysis,
    _open_step_chase,
    _wait_close,
    check_win_safe,
    calc_drawdown_threshold,
    calc_take_profit_target,
    get_martingale_steps,
    run_averaging_series,
    run_martingale_series,
)

# =====================================================================
# [DeepSeek / Исходный код: Интеграция HUD]
# RU: Подключение HUD (визуализация в консоль и экспорт в hud.json).
# EN: Optional HUD integration for live console cards and JSON export.
# =====================================================================
try:
    from hud import print_hud, save_hud_to_json
    HUD_AVAILABLE = True
except ImportError:
    HUD_AVAILABLE = False
    print_hud = None
    save_hud_to_json = None


# =====================================================================
# [DeepSeek / Исходный код: Сетка баланса Reference]
# RU: Расчет ступенчатой сетки базового баланса ("полки") для контроля просадки.
# EN: Stepped reference balance grid calculation for dynamic drawdown tracking.
# =====================================================================
def get_reference_step(balance: float) -> float:
    """RU: Возвращает базовую полку reference баланса. / EN: Returns reference baseline tier for balance."""
    if balance < 10:
        return 0.0
    if balance < 100:
        return float(int(balance // 10) * 10)

    step = 10
    start = 100
    while start * 2 <= balance:
        start *= 2
        step *= 2

    while start + step <= balance:
        start += step
    return float(start)


def get_next_reference_step(balance: float) -> float:
    # [REF_LADDER_OFF_v1] лесенка Reference отключена
    return balance

    if current < 100:
        return current + 10
    if current < 200:
        return current + 10
    if current < 400:
        return current + 20
    if current < 800:
        return current + 40
    if current < 1600:
        return current + 80
    if current < 3200:
        return current + 160
    if current < 6400:
        return current + 320

    step = 640
    start = 6400
    while start + step <= current:
        start *= 2
        step *= 2
    return current + step


# =====================================================================
# [DeepSeek / Исходный код: Ручной режим]
# RU: Ручной режим торговли: показ сигналов или подтверждение каждой сделки.
# EN: Manual trading loop: advisory signal monitor or interactive confirmation.
# =====================================================================
async def run_manual_mode(client, state, stopper, mode):
    logger.info(f"🎮 РУЧНОЙ РЕЖИМ: {mode}")
    logger.info("   Команды: Enter=продолжить, s=сменить пару, q=выход")

    manual_wins = 0
    manual_losses = 0
    manual_skips = 0
    manual_total = 0

    last_payout_check = time.time()

    while True:
        if stopper.requested():
            return

        if time.time() - last_payout_check >= CFG.get("payout_recheck_sec", 600):
            logger.info("🔄 Перепроверка payout всех пар...")
            new_pairs = await load_currency_pairs(client)
            if new_pairs:
                state.update_pairs(new_pairs)
            last_payout_check = time.time()

        pair = state.current_pair()
        logger.info(f"\n🎯 Проверяю {pair}...")

        live_payout = await check_payout(client, pair)
        pmin, pmax = get_payout_range(pair)
        if live_payout is None or live_payout < pmin or live_payout > pmax:
            logger.warning(f"⚠ [{pair}] Payout {live_payout}% вне [{pmin}, {pmax}]%")
            state.change_pair("ручной: payout вне диапазона")
            continue

        logger.info(f"💹 [{pair}] Payout {live_payout:.1f}% — OK")

        signal, entry_price, _ = await full_analysis(client, pair)
        now = datetime.now().strftime('%H:%M:%S')

        if signal:
            if signal == "CALL":
                print(f"\033[94m\n🎯 [{now}] СИГНАЛ: CALL на {pair} @ {entry_price}\033[0m")
                print(f"\033[94m   👉 ВВЕРХ (CALL) — переключитесь на {pair}\033[0m")
            else:
                print(f"\033[91m\n🎯 [{now}] СИГНАЛ: PUT на {pair} @ {entry_price}\033[0m")
                print(f"\033[91m   👉 ВНИЗ (PUT) — переключитесь на {pair}\033[0m")
            logger.info(f"🎯 [{now}] СИГНАЛ: {signal} на {pair} @ {entry_price}")
            _pause_sig = CFG.get("manual_signal_pause_sec", 60)
            logger.info(f"   ⏸ Пауза {_pause_sig}с после сигнала (manual_signal_pause_sec)")
            await stopper.sleep(_pause_sig)

            if mode == "show-only":
                logger.info("   [show-only] Ждём закрытия свечи (60 сек)...")
                await stopper.sleep(65)

                current_price = await get_current_price(client, pair)
                if current_price is not None:
                    is_win = (current_price > entry_price) if signal == "CALL" else (current_price < entry_price)
                    if is_win:
                        manual_wins += 1
                        manual_total += 1
                        print(f"\033[92m   ✅ VIRTUAL WIN (всего: {manual_total})\033[0m")
                    else:
                        manual_losses += 1
                        manual_total += 1
                        print(f"\033[91m   ❌ VIRTUAL LOSS (всего: {manual_total})\033[0m")

                    if manual_total > 0:
                        wr = manual_wins / manual_total * 100
                        print(f"\n📊 [Статистика] ✅ {manual_wins} / ❌ {manual_losses} | Всего: {manual_total} | Winrate: {wr:.1f}%\n")
                else:
                    logger.warning("   [show-only] Не удалось получить цену для проверки")

                if is_win:
                    logger.info("   [show-only] WIN — проверяю ту же пару...")
                else:
                    logger.info("   [show-only] LOSS — смена пары...")
                    state.change_pair("ручной: show-only loss")
                continue

            ans_res = await asyncio.to_thread(
                input, "   Результат? [+ = win / - = loss / 0 = skip / Enter = пропустить]: "
            )
            ans_res = ans_res.strip()
            if ans_res == "+":
                manual_wins += 1
                manual_total += 1
                print(f"\033[92m   ✅ WIN (всего: {manual_total})\033[0m")
            elif ans_res == "-":
                manual_losses += 1
                manual_total += 1
                print(f"\033[91m   ❌ LOSS (всего: {manual_total})\033[0m")
            elif ans_res == "0":
                manual_skips += 1
                print(f"   ⏸ SKIP (пропущено: {manual_skips})")
            else:
                print("   ⏭ Пропущено (без учёта)")

            if manual_total > 0:
                wr = manual_wins / manual_total * 100
                print(f"\n📊 [Статистика] ✅ {manual_wins} / ❌ {manual_losses} / ⏸ {manual_skips} | Всего: {manual_total} | Winrate: {wr:.1f}%\n")

            ans = await asyncio.to_thread(input, "   Нажмите Enter, когда готовы [q=выход]: ")
            ans = ans.strip().lower()
            if ans == "q":
                logger.info("⏹ Выход из ручного режима")
                return

            if mode == "confirm":
                bet_str = await asyncio.to_thread(input, "   Ставка? [1 / 2 / 4 / custom]: ")
                bet_str = bet_str.strip().lower()
                if bet_str == "q":
                    return

                if bet_str in ("", "1"):
                    bet = 1.0
                elif bet_str == "2":
                    bet = 2.0
                elif bet_str == "4":
                    bet = 4.0
                else:
                    try:
                        bet = float(bet_str)
                    except ValueError:
                        logger.warning("   ⚠ Неверная ставка — пропускаю")
                        bet = None

                if bet:
                    ans = await asyncio.to_thread(input, f"   Открыть {signal} ${bet:.2f}? [y/n/s/q]: ")
                    ans = ans.strip().lower()

                    if ans == "q":
                        return
                    elif ans in ("y", "yes", "д", "да"):
                        deal = await _open_deal_raw(client, pair, 0, signal, [bet], stopper, entry_price)
                        if deal:
                            logger.info(f"✅ Открыл {signal} ${bet:.2f} на {pair}")
                            ans = await asyncio.to_thread(input, "   Ждать закрытия? [Enter=да / n=нет]: ")
                            if ans.strip().lower() not in ("n", "no", "н", "нет"):
                                await _wait_close(deal, stopper, state, client)
                    elif ans == "s":
                        state.change_pair("ручной: смена пары")
                        continue
        else:
            logger.info(f"⏸ [{now}] Пропуск на {pair}")
            state.change_pair("ручной: пропуск")
            continue


# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Патч: Реконнект и ротация]
# RU: Главный управляющий класс Trader: жизненный цикл бота, мониторинг просадки,
#     фоновый HUD updater, периодический пересчет бэктеста и ротация пар.
# EN: Master Trader lifecycle class: reconnection loop, drawdown supervisor,
#     background HUD task, periodic stats recalculator, and asset rotation.
# =====================================================================
class Trader:
    def __init__(self, ssid: str, manual_mode: str = None):
        self.ssid = ssid
        self.manual_mode = manual_mode
        self.stopper = StopChecker()
        self.state: Optional[TraderState] = None
        self.empty_candles_count = 0
        self._empty_cycles = 0
        self._last_candles_ok_ts = time.time()
        self.initial_balance = 0.0
        self.reference_balance = 0.0
        self.take_profit_target_usd = None
        self.drawdown_count = 0
        self.last_status_show = 0.0
        self.start_time = time.time()
        self.max_runtime_sec = CFG.get("max_runtime_hours", 24) * 3600
        self.error_streak = 0
        self.max_error_streak = CFG.get("max_error_streak", 5)
        self.consecutive_losses = 0
        self.max_consecutive_losses = CFG.get("pause_after_losses", 4)
        self.pause_after_losses_sec = CFG.get("pause_after_losses_sec", 1800)
        self.double_mode_active = False
        self.double_pnl_start = 0.0
        self._history_updater_enabled = CFG.get("history_updater_enabled", True)
        self._history_update_interval_sec = CFG.get("history_update_interval_min", 15) * 60
        self._history_updater_task: Optional[asyncio.Task] = None
        self._last_limit_warn_trade = None
        self._last_time_warn_trade = None

    async def _hud_updater(self, client):
        """RU: Фоновое обновление hud.json каждые 10 сек. / EN: Background HUD updater (every 10s)."""
        logger.info("PATCH_017: _hud_updater запущен")
        while not self.stopper.requested():
            try:
                await self.state.update_trade_stats_from_closed(client)
                _bal_now = float(await client.balance())
                _lim, _threshold, _desc = calc_drawdown_threshold(
                    self.reference_balance,
                    _bal_now,
                    double_mode=getattr(self.state, "double_mode_active", False),
                )
                _next_ref = get_next_reference_step(self.reference_balance)

                if HUD_AVAILABLE and save_hud_to_json is not None:
                    save_hud_to_json(
                        state=self.state,
                        balance=_bal_now,
                        ref_balance=self.reference_balance,
                        drawdown_threshold=_threshold,
                        next_ref=_next_ref,
                        double_mode=getattr(self.state, "double_mode_active", False),
                    )
            except Exception as e:
                logger.error(f"PATCH_017: hud_updater ERROR: {e}")
            await asyncio.sleep(10)
        logger.info("PATCH_017: _hud_updater остановлен")

    async def _history_updater_loop(self, client):
        """RU: Фоновый сбор и инкрементальное обновление 1m истории свечей (каждые 10-15 мин)."""
        if not self._history_updater_enabled:
            logger.info("🕒 Фоновый апдейтер истории свечей выключен в конфигурации")
            return

        interval_min = max(1, self._history_update_interval_sec // 60)
        logger.info(f"🕒 Фоновый апдейтер истории запущен (интервал: {interval_min} мин)")

        while not self.stopper.requested():
            try:
                # Ожидание следующего интервала короткими шагами (по 5с) с проверкой флага остановки
                wait_deadline = time.time() + self._history_update_interval_sec
                while time.time() < wait_deadline:
                    if self.stopper.requested():
                        return
                    await asyncio.sleep(5)

                if self.stopper.requested():
                    return

                # Приостанавливаем торговлю на время инкрементального сбора истории
                Path("pause.flag").touch()
                logger.info("📥 [History Updater] Пауза торговли (pause.flag) на время обновления истории...")
                await asyncio.sleep(2)  # дать текущей операции/серии завершиться

                try:
                    # [hist_runtime_cfg_v1] конфигурируемые runtime-параметры апдейтера
                    pairs_limit_mode = CFG.get("history_update_pairs_limit", "state")
                    pairs_to_update = None
                    if pairs_limit_mode == "state" and self.state and self.state.pairs:
                        pairs_to_update = list(self.state.pairs)

                    count = int(CFG.get("history_update_count", 50))
                    window_hours = float(CFG.get("history_window_hours", 48.0))
                    max_runtime_sec = float(CFG.get("history_update_max_runtime_sec", 300.0))
                    pause_between = float(CFG.get("history_update_pause_between_pairs_sec", 1.5))

                    from download_history import run_history_update
                    res = await run_history_update(
                        pairs=pairs_to_update,
                        count=count,
                        window_hours=window_hours,
                        client=client,
                        stopper=self.stopper,
                        pause_between_pairs_sec=pause_between,
                        max_runtime_sec=max_runtime_sec,
                    )
                    logger.info(
                        f"✅ [History Updater] Обновление истории завершено: "
                        f"+{res.get('added', 0)} свечей, {res.get('updated_pairs', 0)} пар обновлено"
                    )

                    # Обновляем список пар в состоянии трейдера по свежему WR
                    if CFG.get("pair_stats_enabled", True):
                        try:
                            from pairs_manager import load_currency_pairs
                            new_pairs = await load_currency_pairs(client)
                            if new_pairs and self.state:
                                self.state.update_pairs(new_pairs)
                                logger.info(f"🔄 [History Updater] Пул пар обновлён по свежему WR ({len(new_pairs)} пар)")
                        except Exception as ex_pairs:
                            logger.debug(f"History updater load_currency_pairs: {ex_pairs}")

                except Exception as ex_up:
                    logger.error(f"❌ [History Updater] Ошибка при обновлении истории: {ex_up}")
                finally:
                    Path("pause.flag").unlink(missing_ok=True)
                    logger.info("▶ [History Updater] pause.flag снят, торговля возобновлена")

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"❌ Ошибка в _history_updater_loop: {e}")
                await asyncio.sleep(30)

    async def _check_drawdown(self, client, balance: Optional[float] = None) -> bool:
        """
        RU: Проверка просадки после окончания серии.
            Считает лимит по полному риску серии мартингейла + 30% буфер (режим usd/risk)
            либо процент от Reference баланса (режим percent).
            Возвращает True, если просадка превышена и бота нужно остановить.
        EN: Post-series drawdown verification against dynamic risk limit.
            Returns True if drawdown threshold is breached and trading must stop.
        """
        try:
            current_balance = balance if balance is not None else float(await client.balance())
            if current_balance < 0:
                logger.warning(f"⚠️ Баланс отрицательный (${current_balance:.2f}) — вероятно, баг API.")
                return False
            elif current_balance > self.reference_balance * 3:
                logger.warning(f"⚠️ Баланс подозрительно большой (${current_balance:.2f}) — пропускаю проверку.")
                return False

            _new_ref = get_reference_step(current_balance)
            if _new_ref > self.reference_balance:
                _old_ref = self.reference_balance
                # [REF_LADDER_OFF_v1] self.reference_balance = _new_ref (отключено)
                logger.info(f"📈 Reference обновлён: ${_old_ref:.0f} → ${_new_ref:.0f}")

            _lim, _threshold, _desc = calc_drawdown_threshold(
                self.reference_balance,
                current_balance,
                double_mode=getattr(self.state, "double_mode_active", False)
            )

            if current_balance <= _threshold:
                self.drawdown_count += 1
                dd_val = self.reference_balance - current_balance
                logger.warning(
                    f"\n🛑 ПРОСАДКА #{self.drawdown_count}: Баланс ${current_balance:.2f} ≤ порога ${_threshold:.2f}! "
                    f"(Ref: ${self.reference_balance:.2f}, просадка ${dd_val:.2f} ≥ допустимого лимита ${_lim:.2f} [{_desc}])"
                )
                action = CFG.get("drawdown_action", "stop")
                max_count = CFG.get("drawdown_max_count", 1)
                if action == "stop" or self.drawdown_count >= max_count:
                    logger.error(
                        f"🛑 [СТОП] Достигнут критический уровень просадки (${current_balance:.2f} ≤ ${_threshold:.2f}) — СТОП"
                    )
                    return True

                pause_sec = CFG.get("drawdown_pause_sec", 1800)
                logger.info(f"⏸ Пауза при просадке {pause_sec//60} мин...")
                await self.stopper.sleep(pause_sec)
                # [REF_LADDER_OFF_v1] self.reference_balance = current_balance (отключено)
                logger.info(f"✅ После паузы. Новый reference: ${self.reference_balance:.2f}")
                return False
        except Exception as e:
            logger.debug(f"Ошибка проверки просадки: {e}")
        return False

    def _check_take_profit(self, current_balance: float) -> bool:
        """
        RU: Проверка достижения цели по тейк-профиту за сессию.
            Сравнивает текущий PnL с начала сессии (balance - start_balance) с целевым значением.
            Возвращает True, если цель достигнута и торговлю необходимо немедленно остановить.
        EN: Check if session take profit target has been achieved.
            Compares session PnL (balance - start_balance) with target threshold.
            Returns True if target reached and trading must immediately stop.
        """
        start_bal = getattr(self.state, "start_balance", self.initial_balance)
        if start_bal <= 0 or self.take_profit_target_usd is None or self.take_profit_target_usd <= 0:
            return False

        current_pnl = current_balance - start_bal
        if current_pnl >= self.take_profit_target_usd:
            pnl_pct = (current_pnl / start_bal * 100.0) if start_bal > 0 else 0.0
            logger.info("\n" + "=" * 60)
            logger.info("🎯 [TAKE PROFIT] ЦЕЛЬ ПО ПРИБЫЛИ ДОСТИГНУТА!")
            logger.info(f"   Стартовый баланс: ${start_bal:.2f} | Текущий баланс: ${current_balance:.2f}")
            logger.info(f"   Итоговый PnL:     +${current_pnl:.2f} (+{pnl_pct:.1f}%)")
            logger.info(f"   Цель сессии:      +${self.take_profit_target_usd:.2f}")
            if self.state:
                logger.info(f"   Серий закрыто:    {self.state.total_series} (✅ {self.state.total_wins} / ❌ {self.state.total_losses})")
                logger.info(f"   Всего сделок:     {self.state.total_trades}")
            logger.info("🛑 Автостоп: цель выполнена, торговля успешно завершена!")
            logger.info("=" * 60 + "\n")
            if self.state:
                logger.info(self.state.summary())
            return True
        return False

    def _is_series_active(self) -> bool:
        """
        RU: Проверка, открыта ли сейчас активная незакрытая серия
            (шаг стека > 1, либо PnL серии < 0, либо есть незавершенные сделки в серии).
        EN: Check if an active trading series is currently open
            (ladder step > 1, series PnL < 0, or active series trades > 0).
        """
        if not self.state:
            return False
        cur_step = getattr(self.state, "adaptive_step", 1)
        s_pnl = getattr(self.state, "adaptive_series_pnl", 0.0)
        s_trades = getattr(self.state, "adaptive_series_trades", 0)
        return (cur_step > 1 or s_pnl < -0.001 or s_trades > 0)

    async def run(self):
        """RU: Внешний цикл повторных подключений (до 10 раз). / EN: Outer reconnection supervisor (up to 10 attempts)."""
        max_reconnect = 10
        attempts = 0
        while True:
            try:
                async with PocketOptionAsync(ssid=self.ssid) as client:
                    logger.info("✅ Подключение установлено")
                    await self._run_with_client(client)
                    return
            except (PocketOptionError, ConnectionError, OSError) as e:
                attempts += 1
                logger.warning(f"⚠ Соединение потеряно ({attempts}/{max_reconnect}): {e}")
                if attempts >= max_reconnect:
                    logger.error(f"🛑 {max_reconnect} неудачных реконнектов — СТОП")
                    return
                await asyncio.sleep(10)
                continue
            except KeyboardInterrupt:
                if self.state:
                    logger.info(self.state.summary())
                    print(self.state.summary())
                return

    async def _run_with_client(self, client):
        """RU: Основной рабочий цикл при активном клиенте. / EN: Core trading loop with authenticated client."""
        try:
            balance = float(await client.balance())
            logger.info(f"💰 Баланс: ${balance:.2f}")
        except Exception as e:
            logger.error(f"Ошибка баланса: {e}")
            return

        self.initial_balance = balance
        self.reference_balance = get_reference_step(balance)
        self.drawdown_count = 0

        _lim_init, _thresh_init, _desc_init = calc_drawdown_threshold(
            self.reference_balance,
            balance,
            double_mode=False
        )
        logger.info(
            f"🛡 Защита от просадки: ${_lim_init:.2f} ({_desc_init}), "
            f"порог баланса: ${_thresh_init:.2f} при Ref=${self.reference_balance:.2f}, "
            f"действие: {CFG.get('drawdown_action', 'stop')}"
        )

        tp_target, tp_desc = calc_take_profit_target(balance, CFG)
        self.take_profit_target_usd = tp_target
        if tp_target is not None:
            logger.info(
                f"🎯 Тейк-профит сессии: +{tp_desc} (порог баланса: ${balance + tp_target:.2f})"
            )
        else:
            logger.info("🎯 Тейк-профит сессии: выключен (бесконечность)")

        # Синхронизация режима WR-фильтра (для авто-режима FlipCore/SR_CCI/Classic фильтр включен)
        if not self.manual_mode and not CFG.get("pair_stats_enabled", True):
            logger.info("⚡ [АВТО-РЕЖИМ] Активация 48ч WR-фильтра (pair_stats_enabled: False -> True)")
            CFG["pair_stats_enabled"] = True
            save_config(CFG)
        elif self.manual_mode and CFG.get("pair_stats_enabled", False):
            logger.info("🎮 [РУЧНОЙ РЕЖИМ] Отключение WR-фильтра пар для ручного мониторинга")
            CFG["pair_stats_enabled"] = False

        # [Arena.ai Agent / Патч: Быстрый бэктест по 48ч истории свечей при старте]
        if CFG.get("pair_stats_enabled", True):
            stats_file = _resolve_stats_file()
            stats_path = os.path.join(BASE_DIR, stats_file)
            recalc_int = float(CFG.get("recalc_interval_sec", 18000))
            is_fresh = os.path.exists(stats_path) and (time.time() - os.path.getmtime(stats_path)) < recalc_int

            if not is_fresh:
                strat_name = CFG.get("strategy_mode", "FlipCore")
                logger.info(f"📊 [СТАРТ] Расчет бэктеста для {strat_name} по локальной 48ч истории...")
                t0 = time.time()
                update_pair_stats_if_needed(strategy_mode=strat_name, force=True)
                if not os.path.exists(stats_path):
                    logger.info("📥 Локальные CSV не найдены, первичный сбор истории с Pocket Option...")
                    await update_pair_stats_and_history(client)
                else:
                    logger.info(f"✅ [СТАРТ] Бэктест по 48ч истории готов за {time.time()-t0:.1f}с")
            else:
                logger.info(f"📊 [СТАРТ] Файл статистики {stats_file} свежий (< 5ч), повторный пересчёт пропущен")
        else:
            logger.info("ℹ️ [СТАРТ] Фильтр pair_stats_enabled выключен в конфигурации")

        pairs = await load_currency_pairs(client)
        if not pairs:
            logger.error(
                f"❌ Нет пар с payout: OTC [{CFG['payout_min_otc']}, {CFG['payout_max_otc']}]%, "
                f"REAL [{CFG['payout_min_real']}, {CFG['payout_max_real']}]%"
            )
            return

        self.state = TraderState(pairs)
        self.state.start_timestamp = time.time()
        self.state.tz_offset_hours = CFG.get("log_timezone_offset_hours", 3)
        self.state.start_balance = balance
        logger.info(f"⏱ Статистика: start_timestamp={self.state.start_timestamp:.0f}, счётчики сброшены")

        _hud_task = asyncio.create_task(self._hud_updater(client))
        self._history_updater_task = asyncio.create_task(self._history_updater_loop(client))

        if self.manual_mode:
            logger.info(f"🎮 РУЧНОЙ РЕЖИМ: {self.manual_mode}")
            await run_manual_mode(client, self.state, self.stopper, self.manual_mode)
            return

        logger.info("💡 Остановка: Ctrl+C или создай файл stop.flag")
        logger.info(
            f"📊 Настройки: EXPIRATION={CFG['expiration']}s, "
            f"MIN_CONF={CFG['min_confirmations']}, "
            f"RSI {CFG['rsi_bear_max']}/{CFG['rsi_bull_min']}, "
            f"S/R ±{CFG['sr_proximity_percent']}%, "
            f"ATR≥{CFG['atr_min_percent']}%, "
            f"пропусков: +серия→{CFG['skip_before_change_plus']}, "
            f"-серия→{CFG['skip_before_change_minus']}"
        )

        last_payout_check = time.time()

        while True:
            # RU: Проверка флага внешней паузы / EN: Check external pause flag
            if os.path.exists(PAUSE_FLAG):
                _ps = min(int(CFG.get('pause_check_interval_sec', 10)), 10)
                logger.info(f'⏸ Пауза (pause.flag) — жду {_ps} сек')
                await asyncio.sleep(_ps)
                continue

            # RU: Проверка разрешённых рабочих часов / EN: Working hours filter
            if CFG.get('work_hours_enabled', False):
                _msk_h = (datetime.now(timezone.utc).hour + 3) % 24
                _wh = CFG.get('work_hours', [])
                if _msk_h not in _wh:
                    _ps = min(int(CFG.get('pause_check_interval_sec', 10)), 10)
                    logger.info(f'⏸ Вне рабочих часов ({_msk_h}:00 МСК) — жду {_ps} сек')
                    await asyncio.sleep(_ps)
                    continue

            # RU: Лимит количества сделок за сессию / EN: Session trade count limit
            if CFG.get("max_trades_enabled", False):
                _max_trades = int(CFG.get("max_trades_count", 100))
                if self.state and self.state.total_trades >= _max_trades:
                    if self._is_series_active():
                        cur_step = getattr(self.state, "adaptive_step", 1)
                        s_pnl = getattr(self.state, "adaptive_series_pnl", 0.0)
                        if getattr(self, "_last_limit_warn_trade", None) != self.state.total_trades:
                            self._last_limit_warn_trade = self.state.total_trades
                            logger.warning(
                                f"⏳ Лимит сделок достигнут, но ожидаем закрытия текущей серии... "
                                f"({self.state.total_trades}/{_max_trades} сделок, Шаг {cur_step}, PnL серии: ${s_pnl:+.2f})"
                            )
                    else:
                        logger.warning(
                            f"⏹ Автостоп: достигнут лимит сделок ({self.state.total_trades}/{_max_trades}) | "
                            f"Стек сброшен на Шаг 1, серия закрыта"
                        )
                        if self.state:
                            logger.info(self.state.summary())
                            print(self.state.summary())
                        return

            # [TURNOVER_STOP_v1] Лимит оборота за сессию (0 = без лимита)
            _turnover_limit = float(CFG.get("turnover_limit", 0.0) or 0.0)
            if _turnover_limit > 0 and self.state and getattr(self.state, "turnover", 0.0) >= _turnover_limit:
                if self._is_series_active():
                    cur_step = getattr(self.state, "adaptive_step", 1)
                    s_pnl = getattr(self.state, "adaptive_series_pnl", 0.0)
                    _tv_sig = round(getattr(self.state, "turnover", 0.0), 2)
                    if getattr(self, "_last_limit_warn_turnover", None) != _tv_sig:
                        self._last_limit_warn_turnover = _tv_sig
                        logger.warning(
                            f"⏳ Лимит оборота достигнут, но ожидаем закрытия текущей серии... "
                            f"(${self.state.turnover:.2f}/${_turnover_limit:.2f}, Шаг {cur_step}, PnL серии: ${s_pnl:+.2f})"
                        )
                else:
                    logger.warning(
                        f"⏹ Автостоп: достигнут лимит оборота (${self.state.turnover:.2f}/${_turnover_limit:.2f}) | "
                        f"Стек сброшен на Шаг 1, серия закрыта"
                    )
                    if self.state:
                        logger.info(self.state.summary())
                        print(self.state.summary())
                    return

            # RU: Лимит максимального времени работы / EN: Max runtime limit
            if time.time() - self.start_time >= self.max_runtime_sec:
                hours = self.max_runtime_sec / 3600
                if self._is_series_active():
                    cur_step = getattr(self.state, "adaptive_step", 1)
                    s_pnl = getattr(self.state, "adaptive_series_pnl", 0.0)
                    if getattr(self, "_last_time_warn_trade", None) != self.state.total_trades:
                        self._last_time_warn_trade = self.state.total_trades
                        logger.warning(
                            f"⏳ Лимит времени работы ({hours:.0f}ч) достигнут, но ожидаем закрытия текущей серии... "
                            f"(Шаг {cur_step}, PnL серии: ${s_pnl:+.2f})"
                        )
                else:
                    logger.warning(f"⏹ Автостоп: {hours:.0f} часов работы завершены")
                    if self.state:
                        logger.info(self.state.summary())
                        print(self.state.summary())
                    return

            try:
                if self.stopper.requested():
                    if self.state:
                        await self.state.update_trade_stats_on_stop(client, self.start_time)
                    break

                # RU: Контроль Reference полки и проверка просадки между сериями
                # EN: Reference shelf update and pre-series drawdown guard
                try:
                    current_balance = float(await client.balance())
                    if 0 <= current_balance <= self.reference_balance * 3:
                        _new_ref = get_reference_step(current_balance)
                        if _new_ref > self.reference_balance:
                            _old_ref = self.reference_balance
                            # [REF_LADDER_OFF_v1] self.reference_balance = _new_ref (отключено)
                            logger.info(f"📈 Reference обновлён: ${_old_ref:.0f} → ${_new_ref:.0f}")

                        # Проверяем просадку перед открытием нового цикла (когда нет активной серии)
                        is_between_series = not self._is_series_active()
                        if is_between_series:
                            if await self._check_drawdown(client, current_balance):
                                return
                            if self._check_take_profit(current_balance):
                                return
                except Exception as e:
                    logger.debug(f"Ошибка проверки баланса перед входом: {e}")

                # RU: Отображение карточки HUD каждые 5 минут / EN: HUD card render every 5 mins
                if time.time() - self.last_status_show >= 300:
                    try:
                        await self.state.update_trade_stats_from_closed(client)
                        _bal_now = float(await client.balance())
                        _lim, _threshold, _desc = calc_drawdown_threshold(
                            self.reference_balance,
                            _bal_now,
                            double_mode=getattr(self.state, "double_mode_active", False)
                        )
                        _next_ref = get_next_reference_step(self.reference_balance)

                        if HUD_AVAILABLE and save_hud_to_json is not None:
                            try:
                                save_hud_to_json(
                                    state=self.state,
                                    balance=_bal_now,
                                    ref_balance=self.reference_balance,
                                    drawdown_threshold=_threshold,
                                    next_ref=_next_ref,
                                    double_mode=getattr(self.state, "double_mode_active", False),
                                )
                            except Exception as e:
                                logger.debug(f"save_hud_to_json: {e}")

                        if HUD_AVAILABLE and print_hud is not None:
                            print_hud(
                                state=self.state,
                                balance=_bal_now,
                                ref_balance=self.reference_balance,
                                drawdown_threshold=_threshold,
                                next_ref=_next_ref,
                                double_mode=getattr(self.state, "double_mode_active", False),
                            )
                    except Exception as e:
                        logger.debug(f"Ошибка показа REF/BAL: {e}")
                    self.last_status_show = time.time()

                # RU: Проверка календаря новостей / EN: Economic calendar pause check
                news_pause, news_wait, news_event = check_news_pause()
                if news_pause == "STOP":
                    logger.error("🛑 Новости недоступны — СТОП")
                    return
                if news_pause:
                    logger.info(f"⏸ Пауза до конца новости ({news_wait} сек)...")
                    await self.stopper.sleep(news_wait + 5)
                    continue

                # RU: Регулярная перепроверка доходности пар / EN: Periodically re-evaluate pair payouts
                if time.time() - last_payout_check >= CFG["payout_recheck_sec"]:
                    logger.info("\n🔄 Перепроверка payout всех пар...")
                    new_pairs = await load_currency_pairs(client)
                    if new_pairs:
                        self.state.update_pairs(new_pairs)
                    last_payout_check = time.time()

                # =============================================================
                # [Arena.ai Agent / Патч: Параллельный сканер батчами по 3 пары + догоны шага 2+]
                # RU: Параллельный опрос батчами по 3 пары. При активной серии (Шаг > 1)
                #     сначала проверяется текущая пара; если нет сигнала — мгновенный поиск
                #     лучшего сигнала на других парах пула с сохранением стека.
                # EN: Parallel scanning in batches of 3. On active series (Step > 1),
                #     first probe current pair; if NO_SIGNAL — immediately search remaining
                #     pool pairs in batches of 3, preserving step, bet, and PnL.
                # =============================================================
                is_active_series = self._is_series_active()
                target_pair = None
                target_signal = None
                target_price = None

                if is_active_series:
                    current_pair = self.state.current_pair()
                    cur_step = getattr(self.state, "adaptive_step", 1)
                    cur_pnl = getattr(self.state, "adaptive_series_pnl", 0.0)
                    cur_bet = getattr(self.state, "adaptive_bet", 1.0)
                    logger.info(
                        f"\n🎯 [ДОГОН: Шаг {cur_step}, Ставка ${cur_bet:.2f}, PnL: ${cur_pnl:+.2f}] "
                        f"Проверяю текущую пару {current_pair}..."
                    )

                    # 1. Сначала проверяем текущую пару серии
                    cur_probe = await scan_single_candidate(client, current_pair, force_refresh=True)
                    if cur_probe.get("signal") in ("CALL", "PUT"):
                        self._empty_cycles = 0
                        self._last_candles_ok_ts = time.time()
                        self._last_candles_ok_ts = time.time()
                        target_pair = current_pair
                        target_signal = cur_probe["signal"]
                        target_price = cur_probe["price"]
                        self.state.current_payout = cur_probe.get("payout")
                        logger.info(f"   ⚡ Сигнал подтвержден на текущей паре {current_pair} -> {target_signal} @ {target_price}")
                    else:
                        # 2. На текущей паре NO_SIGNAL — НЕ ЖДЕМ, сразу запускаем параллельный поиск по остальным парам батчами по 3!
                        other_pairs = [p for p in self.state.pairs if p != current_pair and not self.state.is_bad_pair(p)]
                        logger.info(
                            f"   ⏸ На {current_pair} нет сигнала — мгновенный параллельный поиск догона "
                            f"по остальным {len(other_pairs)} парам (батчами по 3)..."
                        )
                        best_other = await find_best_signal_sequential(client, other_pairs, stopper=self.stopper)
                        if best_other:
                            target_pair = best_other["pair"]
                            target_signal = best_other["signal"]
                            target_price = best_other["price"]
                            self.state.set_current_pair(target_pair, reason=f"догон шага {cur_step}")
                            self._empty_cycles = 0
                            self._last_candles_ok_ts = time.time()
                            self._last_candles_ok_ts = time.time()
                            self.state.current_payout = best_other.get("payout")
                            logger.info(
                                f"   🔄 Перенос догона Шаг {cur_step} на пару {target_pair} -> {target_signal} @ {target_price} "
                                f"(Стек сохранен: Шаг {cur_step}, Ставка ${self.state.adaptive_bet:.2f}, PnL: ${self.state.adaptive_series_pnl:+.2f})"
                            )
                        else:
                            self._empty_cycles += 1
                            if self._empty_cycles % 15 == 0:
                                logger.info(f"   ⏸ Нет сигнала ни на текущей паре, ни на остальных {len(other_pairs)} парах (цикл {self._empty_cycles}) — пауза 2с")
                            else:
                                logger.info(f"   ⏸ Нет сигнала ни на текущей паре, ни на остальных {len(other_pairs)} парах — пауза 2с")

                            last_ok = get_last_candles_ok_ts()
                            self._last_candles_ok_ts = max(self._last_candles_ok_ts, last_ok)
                            if time.time() - self._last_candles_ok_ts > 15 * 60:
                                Path("pause.flag").touch()
                                logger.warning("Rate limit suspected: 15 мин без свечей — пауза 30 мин")
                                await self.stopper.sleep(30 * 60)
                                Path("pause.flag").unlink(missing_ok=True)
                                self._last_candles_ok_ts = time.time()
                                set_last_candles_ok_ts(self._last_candles_ok_ts)
                                continue

                            await self.stopper.sleep(2)
                            continue
                else:
                    # Серия НЕ активна (Шаг 1): сканируем пул пар параллельно батчами по 3
                    logger.info(f"\n🔎 [ПОИСК ВХОДА (ШАГ 1)] Параллельное сканирование {len(self.state.pairs)} пар (батчами по 3)...")
                    best = await find_best_signal_sequential(client, self.state.pairs, stopper=self.stopper)
                    if best:
                        self._empty_cycles = 0
                        self._last_candles_ok_ts = time.time()
                        self._last_candles_ok_ts = time.time()
                        target_pair = best["pair"]
                        target_signal = best["signal"]
                        target_price = best["price"]
                        self.state.set_current_pair(target_pair, reason="сигнал шаг 1")
                        self.state.current_payout = best.get("payout")
                        logger.info(
                            f"   ⚡ Вход Шаг 1: {target_pair} -> {target_signal} @ {target_price} "
                            f"(WR 48ч: {best['wr']:.1f}%, Payout: {best['payout']}%)"
                        )
                    else:
                        self._empty_cycles += 1
                        if self._empty_cycles % 15 == 0:
                            logger.info(f"   ⏸ Нет сигналов по всем парам (цикл {self._empty_cycles}) — пауза 2с")
                        else:
                            logger.info("   ⏸ Нет сигналов по всем парам — пауза 2с")

                        last_ok = get_last_candles_ok_ts()
                        self._last_candles_ok_ts = max(self._last_candles_ok_ts, last_ok)
                        if time.time() - self._last_candles_ok_ts > 15 * 60:
                            Path("pause.flag").touch()
                            logger.warning("Rate limit suspected: 15 мин без свечей — пауза 30 мин")
                            await self.stopper.sleep(30 * 60)
                            Path("pause.flag").unlink(missing_ok=True)
                            self._last_candles_ok_ts = time.time()
                            set_last_candles_ok_ts(self._last_candles_ok_ts)
                            continue

                        await self.stopper.sleep(2)
                        continue

                self.empty_candles_count = 0
                self.state.skip_streak = 0
                if CFG.get("averaging_enabled", False):
                    is_win = await run_averaging_series(
                        client, target_pair, target_signal, self.stopper, self.state, target_price
                    )
                else:
                    is_win = await run_martingale_series(
                        client, target_pair, target_signal, self.stopper, self.state, target_price
                    )

                # RU: Логика двойного мартингейла / EN: Double martingale logic
                if CFG.get("double_martingale_enabled", False):
                    last_delta = getattr(self.state, "last_delta", 0.0)
                    if self.state.double_mode_active:
                        self.state.double_pnl_start += last_delta
                        logger.info(f"   📉 PnL от начала удвоения: ${self.state.double_pnl_start:+.2f} (нужно ≥ 0)")
                        if self.state.double_pnl_start >= 0:
                            logger.info("   ✅ Убыток отыгран! Возврат к базе")
                            self.state.double_mode_active = False
                            self.state.double_pnl_start = 0.0
                    elif not is_win and len(getattr(self.state, "last_steps", [])) >= 4 and last_delta < 0:
                        logger.info(f"   🔄 Вход в режим удвоения (4-я проиграла, убыток ${last_delta:.2f})")
                        self.state.double_mode_active = True
                        self.state.double_pnl_start = last_delta

                if is_win is True:
                    self.state.on_win()
                    logger.info(f"✅ Серия плюс — остаёмся на {target_pair}")
                    self.consecutive_losses = 0
                    if await self._check_drawdown(client):
                        return
                elif is_win is False:
                    self.state.on_loss()
                    self.consecutive_losses += 1
                    logger.info(f"❌ Серия минус (подряд: {self.consecutive_losses}/{self.max_consecutive_losses}) — смена пары")
                    self.state.change_pair("серия минус")

                    if await self._check_drawdown(client):
                        return

                    if self.consecutive_losses >= self.max_consecutive_losses:
                        pause_min = self.pause_after_losses_sec // 60
                        logger.warning(f"🛑 {self.consecutive_losses} минусов подряд — пауза {pause_min} мин")
                        await self.stopper.sleep(self.pause_after_losses_sec)
                        self.consecutive_losses = 0
                        logger.info("✅ Пауза окончена — продолжаю")
                elif is_win == "SKIPPED":
                    # RU: Сделка не была открыта (payout изменился/ошибка API) — не является минусом серии!
                    logger.info("   🔄 Вход отменён (payout изменился или API) — смена пары без минуса серии")
                    self.state.change_pair("вход отменен (payout)")
                    await self.stopper.sleep(1)
                    continue
                else:
                    # is_win is None: шаг серии выполнен, серия продолжается в следующем цикле
                    logger.info(f"   🔄 Серия продолжается (Шаг {self.state.adaptive_step}, PnL: ${self.state.adaptive_series_pnl:+.2f})")

                self.error_streak = 0

                try:
                    balance = float(await client.balance())
                    logger.info(f"💰 Баланс: ${balance:.2f}")
                except Exception:
                    pass

                # RU: Проверка достижения Take Profit (в том числе внутри серии!)
                # EN: Check if session Take Profit reached (including mid-series!)
                if self._check_take_profit(balance):
                    return

                # RU: Проверка автостопа по лимиту сделок после закрытия серии
                # EN: Session trade limit autostop check once active series is closed
                if CFG.get("max_trades_enabled", False):
                    _max_trades = int(CFG.get("max_trades_count", 100))
                    if self.state and self.state.total_trades >= _max_trades:
                        if not self._is_series_active():
                            logger.warning(
                                f"⏹ Автостоп: достигнут лимит сделок ({self.state.total_trades}/{_max_trades}) | "
                                f"Текущая серия успешно закрыта (стек сброшен на Шаг 1)"
                            )
                            if self.state:
                                logger.info(self.state.summary())
                                print(self.state.summary())
                            return

                # RU: Проверка автостопа по времени работы после закрытия серии
                # EN: Session runtime limit autostop check once active series is closed
                if time.time() - self.start_time >= self.max_runtime_sec:
                    hours = self.max_runtime_sec / 3600
                    if not self._is_series_active():
                        logger.warning(
                            f"⏹ Автостоп: {hours:.0f} часов работы завершены | "
                            f"Текущая серия успешно закрыта (стек сброшен на Шаг 1)"
                        )
                        if self.state:
                            logger.info(self.state.summary())
                            print(self.state.summary())
                        return

                await self.stopper.sleep(5)

                # RU: Периодический пересчет бэктеста раз в 5 часов по 48ч истории свечей
                # EN: Periodic 5-hour backtest recalculation from 48h candle history
                if not hasattr(self, "_last_recalc"):
                    self._last_recalc = self.start_time
                recalc_int = CFG.get("recalc_interval_sec", 18000)
                if time.time() - self._last_recalc >= recalc_int:
                    pause_sec = CFG.get("recalc_pause_sec", 0)
                    strat_name = CFG.get("strategy_mode", "FlipCore")
                    logger.info(
                        f"\n⏸ [БЭКТЕСТ 48Ч] Проверка истории и бэктест для {strat_name} "
                        f"(торговля приостановлена на время расчёта)..."
                    )
                    t_start_recalc = time.time()

                    if CFG.get("pair_stats_enabled", True):
                        recent_path = os.path.join(BASE_DIR, "pair_stats_recent.json")
                        if os.path.exists(recent_path):
                            try:
                                os.remove(recent_path)
                            except Exception:
                                pass

                        # Быстрый расчет бэктеста из локальных CSV файлов (~2-3 сек)
                        update_pair_stats_if_needed(strategy_mode=strat_name, force=True)

                        new_pairs = await load_currency_pairs(client)
                        if new_pairs:
                            self.state.update_pairs(new_pairs)
                            logger.info(f"🔄 [RECALC] Список пар обновлён по WR бэктеста ({len(new_pairs)} пар)")

                    elapsed_recalc = time.time() - t_start_recalc
                    remain_pause = max(0, pause_sec - elapsed_recalc)
                    if remain_pause > 0:
                        logger.info(f"⏳ Регламентная пауза: ждём ещё {remain_pause/60:.1f} мин...")
                        await self.stopper.sleep(remain_pause)

                    self._last_recalc = time.time()
                    logger.info(f"▶ [БЭКТЕСТ ЗАВЕРШЁН ({elapsed_recalc:.1f}с)] Возобновляем торговлю")

            except KeyboardInterrupt:
                break
            except Exception as e:
                self.error_streak += 1
                logger.error(f"⚠️ Ошибка #{self.error_streak}/{self.max_error_streak}: {e}")

                if self.error_streak >= self.max_error_streak:
                    logger.error(f"🛑 {self.max_error_streak} ошибок подряд — ПОЛНЫЙ СТОП")
                    return

                logger.info("🔄 Переподключение через 30 сек...")
                await self.stopper.sleep(30)
                try:
                    _ = await client.balance()
                    logger.info("✅ Соединение живо")
                    self.error_streak = 0
                except Exception as e2:
                    logger.error(f"❌ Соединение потеряно: {e2} — передаю управление внешнему циклу реконнекта")
                    raise ConnectionError(f"WS lost: {e2}")

        if self._history_updater_task and not self._history_updater_task.done():
            self._history_updater_task.cancel()
        Path("pause.flag").unlink(missing_ok=True)

        if self.state:
            await self.state.update_trade_stats_on_stop(client, self.start_time)
            print("\n" + "=" * 60)
            print(self.state.summary())
            print("=" * 60)
            logger.info(self.state.summary())


# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Двухуровневое меню]
# RU: Главная функция main(): разбор флагов командной строки, проверка SSID,
#     запуск интерактивного меню и инициализация цикла Trader.
# EN: Master main() function: argument parsing, SSID validation,
#     interactive settings menu launch, and Trader session startup.
# =====================================================================
async def main():
    global CFG

    manual_mode = None
    if "--show-only" in sys.argv:
        manual_mode = "show-only"
    if "--confirm" in sys.argv:
        manual_mode = "confirm"
    if manual_mode:
        print(f"\n🎮 РУЧНОЙ РЕЖИМ: {manual_mode}")

    setup_logging()

    print("\n" + "=" * 60)
    print("  PocketOption Analyzer Bot")
    print("  Created with DeepSeek AI assistance")
    print("=" * 60)

    ssid = load_ssid()
    if not ssid:
        logger.error("❌ SSID не найден")
        print("\n⚠️ SSID не задан. Установи переменную PO_SSID")
        print("   или положи SSID в ~/.po_ssid")
        print("\nПодробнее: docs/SSID.md\n")
        return

    if not validate_ssid(ssid):
        logger.error("❌ SSID невалиден (проверь кавычки)")
        print("\n⚠️ SSID невалиден. Проверь строку в ~/.po_ssid")
        print("Подробнее: docs/SSID.md\n")
        return

    logger.info("✅ SSID валиден")

    logger.info("🔎 Проверка подключения к PocketOption API...")
    ssid_ok = False
    try:
        async with PocketOptionAsync(ssid=ssid) as test_client:
            for attempt in range(3):
                try:
                    candles = await test_client.get_candles("EURUSD_otc", 60, 5)
                    if candles and len(candles) > 0:
                        ssid_ok = True
                        logger.info(f"✅ Свечи получены ({len(candles)} шт.)")
                        break
                except Exception as e:
                    logger.debug(f"Попытка {attempt+1}: {e}")
                await asyncio.sleep(2)
    except Exception as e:
        logger.error(f"❌ Ошибка подключения: {e}")

    if not ssid_ok:
        logger.error("❌ SSID не отдаёт свечи — возможно, инвалидирован")
        print("\n⚠️ SSID валиден по формату, но API не отвечает свечами.")
        print("   Обнови SSID через SSID-finder или заново залогинься.")
        print("   Подробнее: docs/SSID.md\n")
        return

    logger.info("✅ SSID работает")

    CFG = load_config()
    CFG = settings_menu(CFG)
    from config_manager import CFG as CM_CFG
    CM_CFG.clear()
    CM_CFG.update(CFG)

    print("\n" + "=" * 60)
    print("  Запуск торговли...")
    print("  Starting trading...")
    print("=" * 60 + "\n")

    trader = Trader(ssid, manual_mode=manual_mode)
    await trader.run()


# =====================================================================
# [DeepSeek / Исходный код: Точка входа]
# RU: Точка входа в скрипт и обработка Ctrl+C.
# EN: Execution entrypoint and keyboard interrupt catcher.
# =====================================================================
if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n⏹ Остановка по Ctrl+C.")
    except Exception as e:
        logger.exception(f"Критическая ошибка: {e}")
        sys.exit(1)
