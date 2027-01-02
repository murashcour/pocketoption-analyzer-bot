# WAIT_CANDLE_START_FIX_v1
# PAYOUT_FRESH_FIX_v1
# -*- coding: utf-8 -*-
"""
execution_engine.py: Исполнение ордеров, управление сериями ставок (Мартингейл, Адаптивная лестница, Усреднение).
Trade execution engine, order routing, martingale ladder sequencing, adaptive d'Alembert scaling, and candle averaging.

[Arena.ai Agent / Рефакторинг]:
  - RU: Выделение движка исполнения ордеров в отдельный модуль;
        реализация и верификация адаптивной лестницы x1.3 (откат -1 на win, подъем +1 на loss, сброс при PnL > 0);
        обязательный повторный анализ сигнала перед каждым шагом (исключение догонов вслепую).
  - EN: Modular extraction of execution engine; implementation & verification of bidirectional
        adaptive geometric ladder x1.3 (step -1 on win, step +1 on loss, reset when series PnL > 0);
        mandatory technical signal analysis before each individual trade (no blind chasing).
[DeepSeek / Исходный код]:
  - RU: Классический мартингейл (фиксированные и процентные ступени), safe check_win, усреднение по forming-свечам.
  - EN: Classic multiplier martingale, fixed tier schedules, check_win timeout guard, forming candle averaging.
"""
import asyncio
import os
import signal
import time
from typing import List, Optional, Tuple

try:
    from BinaryOptionsToolsV2 import PocketOptionError
except ImportError:
    class PocketOptionError(Exception):
        pass
from candles import get_close
from config_manager import CFG, STOP_FLAG, logger
from market_data import (
    _check_momentum,
    _safe_get_balance,
    _wait_candle_start,
    fetch_candles,
    get_current_price,
    get_current_price_from_forming_candle,
)
from pairs_manager import (
    _ensure_good_payout,
    check_payout,
    find_best_signal_batch,
    find_best_signal_sequential,
    get_payout_range,
    scan_single_candidate,
)
from strategy_classic import get_adaptive_expiration
from strategy_orchestrator import full_analysis


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Обработчик остановки (сигналы ОС SIGINT, SIGTERM и файл stop.flag).
# EN: Graceful stop signal monitor (SIGINT, SIGTERM OS interrupts, and stop.flag file).
# =====================================================================
class StopChecker:
    """RU: Перехват команд остановки бота. / EN: Intercept bot shutdown requests."""

    def __init__(self):
        self._stop = False
        signal.signal(signal.SIGINT, self._handler)
        signal.signal(signal.SIGTERM, self._handler)

    def _handler(self, signum, frame):
        logger.warning(f"⏹ Получен сигнал {signum}")
        self._stop = True

    def requested(self) -> bool:
        if self._stop:
            return True
        if os.path.exists(STOP_FLAG):
            logger.warning("⏹ Найден файл stop.flag")
            return True
        return False

    async def sleep(self, seconds: float):
        for _ in range(int(seconds)):
            if self.requested():
                return
            await asyncio.sleep(1)


# =====================================================================
# [Arena.ai Agent / Адаптивная лестница x1.3] + [DeepSeek / Классические ступени]
# RU: Расчет ступеней мартингейла: адаптивная геометрическая лестница x1.3
#     или классическая прогрессия с балансовыми тирами.
# EN: Martingale steps calculation: adaptive x1.3 geometric progression
#     or classic balance tier progression.
# =====================================================================
def get_martingale_steps(
    balance: float = 0.0,
    double_mode: bool = False,
    bet_mode: Optional[str] = None,
    start_bet: Optional[float] = None,
    multiplier: Optional[float] = None,
    max_steps: Optional[int] = None,
) -> List[float]:
    """RU: Ступени мартингейла с поддержкой режимов 'compensation', 'martingale' и 'flat'."""
    bm = (bet_mode or str(CFG.get("bet_mode") or CFG.get("money_management_mode") or "")).lower()
    start = float(start_bet if start_bet is not None else CFG.get("geometric_start_bet", CFG.get("fixed_bet", 1.0)))

    if bm in ("flat", "фикса", "fixed"):
        return [round(start, 2)]

    if bm in ("compensation", "компенсация") or (not bm and CFG.get("adaptive_martingale", False)):
        mult = float(multiplier if multiplier is not None else CFG.get("adaptive_multiplier", 1.3))
        steps_count = int(max_steps if max_steps is not None else CFG.get("adaptive_max_steps", 13))
        return [round(start * (mult ** i), 2) for i in range(steps_count)]

    if bm in ("martingale", "мартингейл"):
        mult = float(multiplier if multiplier is not None else CFG.get("martingale_multiplier", CFG.get("geometric_multiplier", 2.0)))
        steps_count = int(max_steps if max_steps is not None else CFG.get("martingale_steps_count", CFG.get("geometric_max_steps", 5)))
        return [round(start * (mult ** i), 2) for i in range(steps_count)]

    if CFG.get("adaptive_martingale", False):
        start = float(CFG.get("geometric_start_bet", 1.0))
        return [round(start * (CFG.get("adaptive_multiplier", 1.3) ** i), 2)
                for i in range(int(CFG.get("adaptive_max_steps", 13)))]
    return _old_get_martingale_steps(balance, double_mode)


def calc_drawdown_threshold(
    ref_balance: float,
    balance: Optional[float] = None,
    double_mode: bool = False,
    bet_mode: Optional[str] = None,
) -> Tuple[float, float, str]:
    """
    RU: Расчет максимального лимита просадки и критического порога баланса.
        В режиме 'usd' / 'risk':
            Сумма полного риска серии мартингейла + 30% буфер (на отыгрыш).
            Для 13 шагов x1.3: риск 97.63 + 30% = 126.92.
            При Ref=200: порог = 200 - 126.92 = 73.08.
            При Ref=220: порог = 220 - 126.92 = 93.08.
        В режиме 'percent':
            Процентная просадка от Ref (для крупных балансов).
            Порог = Ref * (1 - max_drawdown_percent / 100).
    EN: Calculate drawdown limit and balance threshold.
    Returns: (max_drawdown_limit, drawdown_threshold, mode_description)
    """
    mode = CFG.get("drawdown_mode", "usd")

    if mode in ("usd", "risk"):
        steps = get_martingale_steps(ref_balance, double_mode=double_mode, bet_mode=bet_mode)
        total_risk = round(sum(steps), 2)
        buffer_pct = float(CFG.get("drawdown_buffer_percent", 30.0))
        max_limit = round(total_risk * (1.0 + buffer_pct / 100.0), 2)
        threshold = round(max(0.0, ref_balance - max_limit), 2)
        desc = f"риск ${total_risk:.2f} + {buffer_pct:.0f}% = ${max_limit:.2f}"
        return max_limit, threshold, desc
    else:
        pct = float(
            CFG.get("max_drawdown_percent_double", 50)
            if double_mode
            else CFG.get("max_drawdown_percent", 30)
        )
        max_limit = round(ref_balance * pct / 100.0, 2)
        threshold = round(max(0.0, ref_balance - max_limit), 2)
        desc = f"{pct:.1f}% (${max_limit:.2f})"
        return max_limit, threshold, desc


def calc_take_profit_target(
    start_balance: float,
    cfg: Optional[dict] = None
) -> Tuple[Optional[float], str]:
    """
    RU: Расчет целевого профита в USD и текстовое описание.
        Параметры:
        - take_profit_usd: фиксированная сумма профита в $ (0 = выкл/бесконечность).
        - take_profit_percent: процент профита от стартового баланса (0 = выкл).
    EN: Compute session take profit target in USD and descriptive string.
    Returns: (target_profit_usd, description_str)
    """
    c = cfg if cfg is not None else CFG
    tp_usd = float(c.get("take_profit_usd", 0.0) or 0.0)
    tp_pct = float(c.get("take_profit_percent", 0.0) or 0.0)

    if tp_usd > 0 and tp_pct > 0:
        target = tp_usd
        desc = f"${tp_usd:.2f} ({tp_pct:.1f}%)"
        return target, desc
    elif tp_usd > 0:
        target = tp_usd
        pct = (tp_usd / start_balance * 100.0) if start_balance > 0 else 0.0
        desc = f"${tp_usd:.2f} (+{pct:.1f}%)"
        return target, desc
    elif tp_pct > 0:
        target = round(start_balance * (tp_pct / 100.0), 2)
        desc = f"${target:.2f} (+{tp_pct:.1f}%)"
        return target, desc
    return None, "выкл (бесконечность)"


def _old_get_martingale_steps(balance: float, double_mode: bool = False) -> List[float]:
    """RU: Классический расчет ступеней мартингейла. / EN: Legacy classic martingale step calculation."""
    _mm = CFG.get("martingale_mode", "classic")
    if _mm == "geometric":
        _mult = float(CFG.get("geometric_multiplier", 1.3))
        _max = int(CFG.get("geometric_max_steps", 13))
        _start = float(CFG.get("geometric_start_bet", 1.0))
        _geo_steps = [round(_start * (_mult ** i), 2) for i in range(_max)]
        if double_mode and CFG.get("double_martingale_enabled", False):
            _geo_steps = [round(s * 2, 2) for s in _geo_steps]
        logger.info(f"   PATCH_101: geometric x{_mult} x {_max} steps, start ${_start:.2f}")
        return _geo_steps

    raw_count = CFG.get("martingale_steps_count", 2)
    if isinstance(raw_count, (list, tuple)):
        count = int(raw_count[0]) if raw_count else 2
    elif isinstance(raw_count, str):
        count = int(raw_count.strip()) if raw_count.strip().isdigit() else 2
    else:
        try:
            count = int(raw_count)
        except (ValueError, TypeError):
            count = 2
    count = max(1, min(count, 7))

    base_steps = []
    if CFG.get("balance_tiers_enabled", False):
        tiers = CFG.get("balance_tiers", [])
        for tier in tiers:
            t_min = tier.get("min", 0)
            t_max = tier.get("max")
            if balance >= t_min and (t_max is None or balance < t_max):
                if tier["base_type"] == "fixed_steps":
                    base_steps = list(CFG.get("fixed_steps", [1.0, 2.0, 4.0, 8.0]))[:count]
                elif tier["base_type"] == "usd":
                    base = tier["base_value"]
                    base_steps = [round(base * (2 ** i), 2) for i in range(count)]
                elif tier["base_type"] == "percent":
                    base = round(balance * tier["base_value"] / 100, 2)
                    base_steps = [round(base * (2 ** i), 2) for i in range(count)]
                if t_min >= 1000:
                    logger.warning(f"⚠️ Баланс ≥ $1000. Базовая ставка: ${base_steps[0]:.2f}. Проверьте настройки!")
                break

    if not base_steps:
        if CFG.get("use_fixed_for_long_martingale", True):
            base_steps = list(CFG.get("fixed_steps", [1.0, 2.0, 4.0, 8.0]))[:count]
            if len(base_steps) < count:
                last = base_steps[-1] if base_steps else 1.0
                base_steps += [last] * (count - len(base_steps))
            logger.info(f"   💰 PATCH_063.3: {count} ступеней -> fixed_steps: {base_steps}")
        elif balance < CFG.get("min_balance_for_percent", 100):
            base_steps = list(CFG.get("fixed_steps", [1.0, 2.0, 4.0, 8.0]))[:count]
        else:
            base = round(balance * CFG.get("base_percent", 1.0) / 100, 2)
            base_steps = [round(base * (2 ** i), 2) for i in range(count)]

    if double_mode and CFG.get("double_martingale_enabled", False):
        base_steps = [round(s * 2, 2) for s in base_steps]

    return base_steps


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Открытие ордера с контролем live payout и адаптивной экспирацией.
# EN: Raw deal execution with real-time payout double check and adaptive duration.
# =====================================================================
async def _open_deal_raw(client, p: str, step_idx: int, sig: str, steps: list, stopper, entry_price: float = 0, state=None) -> Optional[dict]:
    try:
        bet = steps[step_idx] if (isinstance(steps, list) and 0 <= step_idx < len(steps)) else (steps[0] if steps else 1.0)

        live_payout = await check_payout(client, p, force=True)
        pmin, pmax = get_payout_range(p)
        if live_payout is None or live_payout < pmin or live_payout > pmax:
            logger.warning(f"   ⚠ FIX_SESSION: Payout изменился перед открытием: {live_payout}% вне [{pmin}, {pmax}]%. Отмена сделки.")
            return None

        if live_payout <= 10:
            logger.warning(f"   ⚠ Payout слишком низкий ({live_payout}%) — отмена сделки.")
            return None

        _expiration = CFG.get("expiration", 60)
        if CFG.get("adaptive_expiration_enabled", True):
            try:
                tf = int(CFG.get("flip_core_timeframe", CFG.get("timeframe", 60)))
                _c1_adapt = await fetch_candles(client, p, tf, 30)
                if _c1_adapt and len(_c1_adapt) >= CFG.get("atr_period", 14) + 1:
                    _price_adapt = entry_price if entry_price > 0 else get_close(_c1_adapt[-1])
                    _expiration = get_adaptive_expiration(_c1_adapt, _price_adapt)
                    logger.info(f"   ⏱ Адаптивная экспирация: {_expiration} сек (TF={tf}s, ATR)")
            except Exception as _e:
                logger.debug(f"adaptive error: {_e}")

        t0 = time.time()
        if sig == "CALL":
            trade_id, _ = await client.buy(p, bet, _expiration)
        else:
            trade_id, _ = await client.sell(p, bet, _expiration)
        dt = time.time() - t0

        deal = {
            "id": trade_id,
            "pair": p,
            "entry": entry_price,
            "amount": bet,
            "signal": sig,
            "open_time": time.time(),
            "step": step_idx + 1,
            "payout": live_payout,
            "expiration": _expiration,
        }
        if state is not None:
            state.trade_ids.append(trade_id)
        dir_str = "ВВЕРХ ⬆️ (CALL)" if sig == "CALL" else "ВНИЗ ⬇️ (PUT)"
        d_color = "\033[94m" if sig == "CALL" else "\033[91m"
        d_reset = "\033[0m"
        logger.info(f"📈 [{step_idx+1}/{len(steps)}] Открыл ${bet:.2f} {dir_str} на {p} (за {dt:.2f} сек, payout {live_payout}%)")
        print(f"{d_color}📈 [{step_idx+1}/{len(steps)}] Открыл ${bet:.2f} {dir_str} на {p} (за {dt:.2f} сек, payout {live_payout}%){d_reset}")
        return deal
    except (PocketOptionError, ConnectionError, OSError) as e:
        logger.error(f"❌ СЕТЕВАЯ ошибка открытия: {e}")
        raise
    except Exception as e:
        logger.error(f"❌ Ошибка открытия: {e}")
        return None


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Безопасный запрос исхода сделки по ID с защитой от зависания таймаутом.
# EN: Safe win checking by trade ID with 5.0s timeout guard.
# =====================================================================
async def check_win_safe(client, trade_id: str) -> Optional[dict]:
    try:
        result = await asyncio.wait_for(client.check_win(trade_id), timeout=5.0)
        logger.info(f"   [CHECK_WIN] {trade_id}: {result}")
        return result
    except Exception as e:
        logger.warning(f"   [CHECK_WIN] {trade_id}: ERROR {e}")
        return None


async def _wait_close(deal: dict, stopper, state=None, client=None):
    """RU: Ожидание экспирации и фиксация результата. / EN: Wait for deal expiration and record outcome."""
    last_open_time = deal["open_time"]
    _exp_wait = deal.get("expiration", CFG["expiration"])
    remaining = max(0, _exp_wait - (time.time() - last_open_time)) + 5
    logger.info(f"⏳ Ждём закрытия сделки #{deal['step']} (~{remaining:.0f} сек)...")
    await stopper.sleep(remaining)

    logger.info(f"   [WAIT_CLOSE] state={state is not None}, client={client is not None}, trade_id={deal.get('id')}")

    try:
        trade_id = deal.get("id")
        if trade_id and client:
            result = await check_win_safe(client, trade_id)
            if result:
                res_raw = str(result.get("result", "")).lower()
                profit = float(result.get("profit", 0))
                is_tie = (res_raw in ("tie", "draw")) or (profit == 0 and res_raw != "loss")
                is_win = (res_raw == "win") or (profit > 0)
                deal["is_win"] = is_win
                deal["is_tie"] = is_tie
                deal["profit"] = profit
                res_label = '🟡 TIE' if is_tie else ('✅ WIN' if is_win else '❌ LOSS')
                logger.info(f"🏁 Сделка #{deal['step']} закрыта: {res_label} (profit={profit})")
            else:
                logger.warning(f"   ⚠ check_win вернул None для {trade_id}")
        else:
            logger.warning(f"   ⚠ trade_id пустой или client отсутствует (deal={deal})")
    except Exception as e:
        logger.warning(f"   ⚠ Ошибка check_win: {e}")


async def _check_first_30s(client, pair: str, signal: str, entry_price: float):
    """RU: Промежуточный экспресс-чек на 30-й секунде. / EN: T+30s interim momentum check."""
    try:
        current_price = await get_current_price_from_forming_candle(client, pair)
        if current_price is None:
            current_price = await get_current_price(client, pair)

        if current_price is None:
            logger.warning("   ⚠️ Цена не получена при T+30 — STEP2_NOW (безопасно)")
            return "STEP2_NOW"

        if signal == "CALL":
            in_profit = current_price > entry_price
        else:
            in_profit = current_price < entry_price

        status = "+" if in_profit else "-"
        logger.info(f"   Проверка T+30 | Цена {current_price:.5f} | 1-я: {status}")

        return "WAIT_CLOSE" if in_profit else "STEP2_NOW"
    except Exception as e:
        logger.error(f"❌ Ошибка T+30 проверки: {e}")
        return "STEP2_NOW"


# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Анализ перед сделкой]
# RU: Вход 1-й ступени и промежуточные шаги с обязательным анализом.
# EN: Step 1 entry and intermediate steps with mandatory technical analysis.
# =====================================================================
async def _open_step_1(client, pair: str, signal: str, entry_price: float,
                        steps: list, stopper, state=None):
    pass_number = 0
    pairs_tried = 0
    max_pairs = len(state.pairs) if state else 20
    start_time = time.time()
    last_log_time = start_time

    while True:
        if stopper.requested():
            return None, None, None

        if time.time() - last_log_time >= 300:
            elapsed_min = (time.time() - start_time) / 60
            logger.info(f"   🔍 Ищу 1-ю: круг {pass_number+1}, пар {pairs_tried}, время {elapsed_min:.0f} мин")
            last_log_time = time.time()

        if CFG.get("wait_candle_start_enabled", True):
            if not await _wait_candle_start(stopper, max_sec=CFG.get("candle_start_max_sec", 8)):
                return None, None, None
        else:
            logger.info("   ⏱ Используем исходный сигнал (без перепроверки, как в усреднении)")

        logger.info("   ⏱ Пауза 1 сек перед открытием...")
        await stopper.sleep(1)

        ok = await _check_momentum(client, pair, signal, entry_price)
        if not ok:
            logger.info(f"   ⏸ Momentum против {pair} — меняю пару")
            if state is not None:
                state.change_pair("1-я momentum против")
                pair = state.current_pair()
                pairs_tried += 1

                live_payout = await check_payout(client, pair, force=True)
                pmin, pmax = get_payout_range(pair)
                if live_payout is None or live_payout < pmin or live_payout > pmax:
                    await stopper.sleep(2)
                    if pairs_tried >= max_pairs:
                        pass_number += 1
                        await stopper.sleep(CFG.get("step3_pause_between_circles_sec", 30))
                        pairs_tried = 0
                    continue

                new_sig, new_entry, _ = await full_analysis(client, pair)
                if new_sig is not None:
                    signal, entry_price = new_sig, new_entry
                    continue
                else:
                    signal = None
                    entry_price = 0.0
            await stopper.sleep(2)

            if pairs_tried >= max_pairs:
                pass_number += 1
                await stopper.sleep(CFG.get("step3_pause_between_circles_sec", 30))
                pairs_tried = 0
            continue

        deal = await _open_deal_raw(client, pair, 0, signal, steps, stopper, entry_price, state)
        if deal is None:
            logger.warning("   ⚠ Ошибка открытия (payout?) — смена пары")
            if state is not None:
                state.change_pair("1-я: отмена открытия (payout)")
                pair = state.current_pair()
                pairs_tried += 1
            await stopper.sleep(2)
            if pairs_tried >= max_pairs:
                pass_number += 1
                await stopper.sleep(CFG.get("step3_pause_between_circles_sec", 30))
                pairs_tried = 0
            continue

        entry_price = deal["entry"]
        return pair, deal, entry_price


async def _open_step_analysis(client, pair: str, signal: str, entry_price: float,
                              steps: list, stopper, state=None, step_idx: int = 0):
    pass_number = 0
    pairs_tried = 0
    max_pairs = len(state.pairs) if state else 20
    start_time = time.time()
    last_log_time = start_time
    safe_entry = float(entry_price) if isinstance(entry_price, (int, float)) else 0.0

    while True:
        if stopper.requested():
            return None, None, None
        if time.time() - last_log_time >= 300:
            elapsed_min = (time.time() - start_time) / 60
            logger.info(f"   🔍 Ищу {step_idx+1}-ю (анализ): круг {pass_number+1}, пар {pairs_tried}, время {elapsed_min:.0f} мин")
            last_log_time = time.time()

        if CFG.get("wait_candle_start_enabled", False):
            if not await _wait_candle_start(stopper, max_sec=CFG.get("candle_start_max_sec", 8)):
                return None, None, None

        new_sig, new_entry, reason = await full_analysis(client, pair, force_refresh=True)
        if new_sig is None:
            if reason == "NO_DATA" and state is not None:
                state.mark_bad_pair(pair, minutes=10)
            logger.info(f"   ⏸ {step_idx+1}-я (анализ): нет сигнала на {pair} — последовательный поиск по пулу (с кэшированием)...")
            found_other = False
            if state is not None and hasattr(state, "pairs") and len(state.pairs) > 1:
                other_pairs = [p for p in state.pairs if p != pair]
                best_other = await find_best_signal_sequential(client, other_pairs, stopper=stopper)
                if best_other:
                    pair = best_other["pair"]
                    new_sig = best_other["signal"]
                    new_entry = best_other["price"]
                    state.set_current_pair(pair, reason=f"{step_idx+1}-я догон")
                    logger.info(f"   🔄 Перенос шага {step_idx+1} на пару {pair} -> {new_sig} @ {new_entry}")
                    found_other = True
            if not found_other:
                await stopper.sleep(2)
                continue
        if new_sig != signal:
            logger.info(f"   ⚠ {step_idx+1}-я (анализ): сигнал изменился ({signal} → {new_sig}) — открываю новый")
        signal = new_sig
        if state is not None:
            state.last_signal = signal
        safe_entry = float(new_entry) if isinstance(new_entry, (int, float)) else 0.0

        await stopper.sleep(1)
        ok = await _check_momentum(client, pair, signal, safe_entry)
        if not ok:
            logger.info(f"   ⏸ {step_idx+1}-я (анализ): momentum против — меняю пару")
            if state is not None:
                state.change_pair(f"{step_idx+1}-я momentum против")
                pair = state.current_pair()
                pairs_tried += 1
            await stopper.sleep(2)
            if pairs_tried >= max_pairs:
                pass_number += 1
                await stopper.sleep(CFG.get("step3_pause_between_circles_sec", 30))
                pairs_tried = 0
            continue

        deal = await _open_deal_raw(client, pair, step_idx, signal, steps, stopper, safe_entry, state)
        if deal is None:
            logger.warning(f"   ⚠ Ошибка открытия {step_idx+1}-й (payout?) — смена пары")
            if state is not None:
                state.change_pair(f"{step_idx+1}-я: отмена открытия")
                pair = state.current_pair()
                pairs_tried += 1
            await stopper.sleep(2)
            if pairs_tried >= max_pairs:
                pass_number += 1
                await stopper.sleep(CFG.get("step3_pause_between_circles_sec", 30))
                pairs_tried = 0
            continue

        final_entry = float(deal.get("entry", safe_entry)) if isinstance(deal, dict) else safe_entry
        return pair, deal, final_entry


async def _open_step_chase(client, pair: str, signal: str, steps: list, stopper, state=None, entry_price: float = 0, step_idx: int = 1):
    """RU: Быстрый догон при чистом мартингейле. / EN: Fast chase step for pure martingale."""
    pair, changed, ok = await _ensure_good_payout(client, pair, f"{step_idx+1}-я", state, stopper)
    if not ok:
        return pair, None

    safe_entry = float(entry_price) if isinstance(entry_price, (int, float)) else 0.0

    if changed:
        logger.info(f"   🔄 Пара сменилась на {pair} из-за payout — экспресс-анализ новой пары")
        new_sig, new_entry, reason = await full_analysis(client, pair, force_refresh=True)
        if new_sig is None:
            logger.info(f"   ⏸ Новая пара {pair}: нет сигнала ({reason}) — пропуск")
            return pair, None
        signal = new_sig
        safe_entry = float(new_entry) if isinstance(new_entry, (int, float)) else 0.0
        if state is not None:
            state.last_signal = signal

    logger.info(f"   📈 {step_idx+1}-я ступень СРАЗУ (догон)")
    deal = await _open_deal_raw(client, pair, step_idx, signal, steps, stopper, safe_entry, state)
    return pair, deal


async def _open_step_2(client, pair: str, signal: str, steps: list, stopper,
                        with_analysis: bool = False, state=None, entry_price: float = 0):
    if not with_analysis:
        logger.info("   📈 2-я ступень СРАЗУ (момент минус)")
        deal = await _open_deal_raw(client, pair, 1, signal, steps, stopper, entry_price, state)
        return pair, deal

    pair, changed, ok = await _ensure_good_payout(client, pair, "2-я", state, stopper)
    if not ok:
        return pair, None

    if CFG.get("pure_martingale", False) and not changed:
        logger.info(f"   📈 2-я ступень СРАЗУ по исходному сигналу {signal} (pure_martingale)")
        deal = await _open_deal_raw(client, pair, 1, signal, steps, stopper, entry_price, state)
        return pair, deal

    if changed:
        logger.info(f"   📈 2-я ступень с ПОЛНЫМ АНАЛИЗОМ (пара сменилась → {pair})")
    else:
        logger.info("   📈 2-я ступень с ПОЛНЫМ АНАЛИЗОМ")

    return await _open_step_loop(client, pair, steps, stopper, state, 1, "2-я")


async def _open_step_3(client, pair: str, signal: str, steps: list, stopper,
                        with_analysis: bool = False, state=None, entry_price: float = 0):
    pair, _, ok = await _ensure_good_payout(client, pair, "3-я", state, stopper)
    if not ok:
        return pair, None
    logger.info("   📈 3-я ступень с ПОЛНЫМ АНАЛИЗОМ")
    return await _open_step_loop(client, pair, steps, stopper, state, 2, "3-я", wait_candle=True)


async def _open_step_4(client, pair: str, signal: str, steps: list, stopper,
                        with_analysis: bool = False, state=None, entry_price: float = 0):
    pair, changed, ok = await _ensure_good_payout(client, pair, "4-я", state, stopper)
    if not ok:
        return pair, None

    if CFG.get("pure_martingale", False) and not changed:
        logger.info(f"   📈 4-я ступень СРАЗУ по исходному сигналу {signal} (pure_martingale)")
        deal = await _open_deal_raw(client, pair, 3, signal, steps, stopper, entry_price)
        return pair, deal

    logger.info(f"   📈 4-я ступень с ПОЛНЫМ АНАЛИЗОМ (пара сменилась → {pair})")
    return await _open_step_loop(client, pair, steps, stopper, state, 3, "4-я", wait_candle=True)


async def _open_step_5(client, pair: str, signal: str, steps: list, stopper,
                        with_analysis: bool = False, state=None, entry_price: float = 0):
    if not with_analysis:
        logger.info("   📈 5-я ступень СРАЗУ (момент минус)")
        deal = await _open_deal_raw(client, pair, 4, signal, steps, stopper, entry_price, state)
        return pair, deal

    pair, changed, ok = await _ensure_good_payout(client, pair, "5-я", state, stopper)
    if not ok:
        return pair, None

    if CFG.get("pure_martingale", False) and not changed:
        logger.info(f"   📈 5-я ступень СРАЗУ по исходному сигналу {signal} (pure_martingale)")
        deal = await _open_deal_raw(client, pair, 4, signal, steps, stopper, entry_price, state)
        return pair, deal

    return await _open_step_loop(client, pair, steps, stopper, state, 4, "5-я")


async def _open_step_6(client, pair: str, signal: str, steps: list, stopper,
                        with_analysis: bool = False, state=None, entry_price: float = 0):
    pair, _, ok = await _ensure_good_payout(client, pair, "6-я", state, stopper)
    if not ok:
        return pair, None
    logger.info("   📈 6-я ступень с ПОЛНЫМ АНАЛИЗОМ")
    return await _open_step_loop(client, pair, steps, stopper, state, 5, "6-я", wait_candle=True)


async def _open_step_7(client, pair: str, signal: str, steps: list, stopper,
                        with_analysis: bool = False, state=None, entry_price: float = 0):
    if not with_analysis:
        logger.info("   📈 7-я ступень СРАЗУ (момент минус)")
        deal = await _open_deal_raw(client, pair, 6, signal, steps, stopper, entry_price, state)
        return pair, deal

    pair, changed, ok = await _ensure_good_payout(client, pair, "7-я", state, stopper)
    if not ok:
        return pair, None

    if CFG.get("pure_martingale", False) and not changed:
        logger.info(f"   📈 7-я ступень СРАЗУ по исходному сигналу {signal} (pure_martingale)")
        deal = await _open_deal_raw(client, pair, 6, signal, steps, stopper, entry_price, state)
        return pair, deal

    return await _open_step_loop(client, pair, steps, stopper, state, 6, "7-я")


async def _open_step_loop(client, pair: str, steps: list, stopper, state, step_idx: int, step_name: str, wait_candle: bool = False):
    """RU: Унифицированный цикл входа в ступень. / EN: Unified step analysis and entry loop."""
    pass_number = 0
    pairs_tried = 0
    max_pairs = len(state.pairs) if state else 20
    start_time = time.time()
    last_log_time = start_time

    while True:
        if stopper.requested():
            return None, None

        if time.time() - last_log_time >= 300:
            elapsed_min = (time.time() - start_time) / 60
            logger.info(f"   🔍 Ищу {step_name}: круг {pass_number+1}, пар {pairs_tried}, время {elapsed_min:.0f} мин")
            last_log_time = time.time()

        new_signal, new_entry, reason = await full_analysis(client, pair)
        if new_signal is None:
            if reason == "NO_DATA" and state is not None:
                state.mark_bad_pair(pair, minutes=10)
            logger.info(f"   ⏸ {step_name} (анализ): нет сигнала на {pair} — последовательный поиск по пулу (с кэшированием)...")
            found_other = False
            if state is not None and hasattr(state, "pairs") and len(state.pairs) > 1:
                other_pairs = [p for p in state.pairs if p != pair]
                best_other = await find_best_signal_sequential(client, other_pairs, stopper=stopper)
                if best_other:
                    pair = best_other["pair"]
                    new_signal = best_other["signal"]
                    new_entry = best_other["price"]
                    state.set_current_pair(pair, reason=f"{step_name} догон")
                    logger.info(f"   🔄 Перенос {step_name} на пару {pair} -> {new_signal} @ {new_entry}")
                    found_other = True
            if not found_other:
                await stopper.sleep(2)
                continue

        logger.info(f"   ✅ {step_name} (анализ): сигнал {new_signal} @ {new_entry}")

        if wait_candle and CFG.get("wait_candle_start_step3_4", True):
            if not await _wait_candle_start(stopper, max_sec=CFG.get("candle_start_max_sec", 8)):
                return None, None

        ok = await _check_momentum(client, pair, new_signal, new_entry)
        if not ok:
            logger.info(f"   ⏸ {step_name} (анализ): momentum против — меняю пару")
            if state is not None:
                state.change_pair(f"{step_name} momentum против")
                pair = state.current_pair()
                pairs_tried += 1
            await stopper.sleep(2)
            if pairs_tried >= max_pairs:
                pass_number += 1
                await stopper.sleep(CFG.get("step3_pause_between_circles_sec", 30))
                pairs_tried = 0
            continue

        deal = await _open_deal_raw(client, pair, step_idx, new_signal, steps, stopper, new_entry, state)
        if deal is None:
            logger.warning(f"   ⚠ Ошибка открытия {step_name} (payout?) — смена пары")
            if state is not None:
                state.change_pair(f"{step_name}: отмена открытия (payout)")
                pair = state.current_pair()
                pairs_tried += 1
            await stopper.sleep(2)
            if pairs_tried >= max_pairs:
                pass_number += 1
                await stopper.sleep(CFG.get("step3_pause_between_circles_sec", 30))
                pairs_tried = 0
            continue
        return pair, deal


# =====================================================================
# [Arena.ai Agent / Адаптивная лестница] + [DeepSeek / Классическая серия]
# RU: Выполнение серии ставок: адаптивная лестница x1.3 (с двунаправленным
#     шагом и сбросом при профите) либо классическая серия догонов.
# EN: Series execution orchestrator: bidirectional adaptive ladder x1.3
#     (step rollback on win, advance on loss) or classic multi-step martingale.
# =====================================================================
async def run_martingale_series(client, pair: str, signal: str, stopper: StopChecker, state, entry_price: float = 0) -> bool:
    try:
        B_start = float(await client.balance())
    except Exception:
        return False

    bm = str(CFG.get("bet_mode") or CFG.get("money_management_mode") or "").lower()
    _adaptive = (bm in ("compensation", "компенсация")) or (not bm and CFG.get("adaptive_martingale", False))

    # -----------------------------------------------------------------
    # [Arena.ai Agent / Патч: Лестница x1.3]
    # RU: Адаптивный геометрический мартингейл (Лестница d'Alembert x1.3)
    # EN: Adaptive geometric martingale ladder (d'Alembert x1.3 scaling)
    # -----------------------------------------------------------------
    if _adaptive and state is not None:
        _start_bet = float(CFG.get("geometric_start_bet", 1.0))
        _max_steps = int(CFG.get("adaptive_max_steps", 13))
        _mult = float(CFG.get("adaptive_multiplier", 1.3))
        _threshold = float(CFG.get("adaptive_profit_threshold", 0.01))

        cur_step = getattr(state, "adaptive_step", 1)
        cur_bet = getattr(state, "adaptive_bet", _start_bet)
        series_pnl = getattr(state, "adaptive_series_pnl", 0.0)
        series_trades = getattr(state, "adaptive_series_trades", 0)
        step_num = series_trades + 1
        cur_series = state.total_series + 1

        _reset_bet_after = int(CFG.get("reset_bet_after_losses", 6))
        if _reset_bet_after > 0 and cur_step > _reset_bet_after:
            cur_bet = _start_bet
            state.adaptive_bet = cur_bet
            logger.info(
                f"   🛡 [ЗАЩИТА СТАВКИ] Шаг серии {cur_step} > {_reset_bet_after} — ставка сброшена к базе ${_start_bet:.2f} "
                f"(попытка {cur_step}/{_max_steps}, PnL серии: ${series_pnl:+.2f})"
            )
        else:
            expected_bet = round(_start_bet * (_mult ** (cur_step - 1)), 2)
            if abs(cur_bet - expected_bet) > 0.05:
                cur_bet = expected_bet
                state.adaptive_bet = cur_bet

        direction_str = "ВВЕРХ ⬆️ (CALL)" if signal == "CALL" else "ВНИЗ ⬇️ (PUT)"
        logger.info(
            f"\n🎬 [ADAPTIVE] Серия #{cur_series} | Шаг {step_num} {direction_str} на {pair} | "
            f"Ставка: ${cur_bet:.2f} (уровень {cur_step}/{_max_steps}) | Серия PnL: ${series_pnl:+.2f} | Баланс: ${B_start:.2f}"
        )

        state.last_signal = signal
        safe_entry = float(entry_price) if isinstance(entry_price, (int, float)) else 0.0

        # [WAIT_CANDLE_START_FIX_v1] Ожидание начала 1м свечи перед открытием сделки
        if CFG.get("wait_candle_start_enabled", True):
            if not await _wait_candle_start(stopper, max_sec=CFG.get("candle_start_max_sec", 8)):
                logger.warning(f"   ⚠ WAIT_CANDLE_START_FIX_v1: _wait_candle_start прерван (stopper) — отмена входа")
                return False
            logger.info(f"   ⏱ WAIT_CANDLE_START_FIX_v1: свеча синхронизирована, открываю сделку шага {step_num}")

        deal = await _open_deal_raw(client, pair, 0, signal, [cur_bet], stopper, safe_entry, state)
        if deal is None:
            logger.info(f"❌ [ADAPTIVE] Сделка шага {cur_step} не открыта — отмена входа (payout/ошибка)")
            if state is not None:
                state.on_skip()
            return "SKIPPED"
        deal["step"] = cur_step

        await _wait_close(deal, stopper, state, client)
        if stopper.requested():
            return False

        # RU: Гарантированный сброс кэша свечей по паре после закрытия сделки
        try:
            from market_data import clear_candles_cache
            clear_candles_cache(pair)
        except Exception:
            pass

        is_win = deal.get("is_win")
        is_tie = deal.get("is_tie", False)
        deal_profit = deal.get("profit")

        if is_win is None and not is_tie:
            try:
                B_now = float(await client.balance())
                delta = B_now - B_start
                if abs(delta) < 0.01:
                    is_tie = True
                    is_win = False
                    deal_profit = 0.0
                elif delta > 0:
                    is_win = True
                    deal_profit = delta
                else:
                    is_win = False
                    deal_profit = delta
            except Exception:
                is_win = False
                deal_profit = -cur_bet

        # RU: Фиксируем сделку в статистике состояния строго один раз
        # EN: Record trade outcome into session state exactly once
        if state is not None:
            state.record_trade(is_win=is_win, attempt=cur_step, is_tie=is_tie, pair=pair)

        if is_tie:
            logger.info(
                f"🟡 [ADAPTIVE] TIE (возврат ставки ${cur_bet:.2f}) | Повтор шага {state.adaptive_step} | "
                f"Серия PnL: ${state.adaptive_series_pnl:+.2f}"
            )
            return None

        if is_win:
            if state is not None:
                if pair in state.pair_consecutive_losses:
                    state.pair_consecutive_losses[pair] = 0
                state.global_consecutive_losses = 0

            win_profit = float(deal_profit) if deal_profit and deal_profit > 0 else round(cur_bet * 0.90, 2)
            state.adaptive_series_pnl += win_profit
            state.adaptive_series_trades += 1
            state.last_delta = win_profit

            # RU: Если совокупный профит серии положителен — серия закрыта WIN, сброс на шаг 1
            # EN: If cumulative series PnL > threshold -> series closed as WIN, reset to step 1
            if state.adaptive_series_pnl >= _threshold:
                logger.info(
                    f"🏆 [ADAPTIVE] СЕРИЯ ВЫИГРАНА! Сделок: {state.adaptive_series_trades}, "
                    f"Итоговый PnL: +${state.adaptive_series_pnl:.2f} | Сброс на Шаг 1 (${_start_bet:.2f})"
                )
                state.adaptive_step = 1
                state.adaptive_bet = _start_bet
                state.adaptive_series_pnl = 0.0
                state.adaptive_series_trades = 0
                return True
            else:
                # RU: Проверка достижения Take Profit внутри незавершённой серии
                if getattr(state, "start_balance", 0.0) > 0:
                    tp_target, _ = calc_take_profit_target(state.start_balance, CFG)
                    if tp_target is not None:
                        try:
                            B_curr = float(await client.balance())
                        except Exception:
                            B_curr = B_start + win_profit
                        if (B_curr - state.start_balance) >= tp_target:
                            logger.info(
                                f"🎯 [TAKE PROFIT] Цель достигнута внутри серии на шаге {state.adaptive_series_trades}! "
                                f"Баланс: ${B_curr:.2f}, PnL: +${B_curr - state.start_balance:.2f} (цель +${tp_target:.2f})"
                            )
                            state.adaptive_step = 1
                            state.adaptive_bet = _start_bet
                            state.adaptive_series_pnl = 0.0
                            state.adaptive_series_trades = 0
                            return True

                old_step = state.adaptive_step
                state.adaptive_step = max(1, state.adaptive_step - 1)
                if _reset_bet_after > 0 and state.adaptive_step > _reset_bet_after:
                    state.adaptive_bet = _start_bet
                else:
                    state.adaptive_bet = round(_start_bet * (_mult ** (state.adaptive_step - 1)), 2)
                logger.info(
                    f"✅ [ADAPTIVE] WIN (+${win_profit:.2f}) | Откат стека: {old_step} → {state.adaptive_step} | "
                    f"След. ставка: ${state.adaptive_bet:.2f} | Серия PnL: ${state.adaptive_series_pnl:+.2f}"
                )
                return None
        else:
            loss_amount = abs(float(deal_profit)) if deal_profit and deal_profit < 0 else cur_bet
            state.adaptive_series_pnl -= loss_amount
            state.adaptive_series_trades += 1
            state.last_delta = -loss_amount
            old_step = state.adaptive_step
            state.adaptive_step += 1

            if state is not None:
                # ВАЖНО: state.record_trade() уже учёл этот убыток в pair_consecutive_losses и global_consecutive_losses!
                # Повторный инкремент исключён.
                p_losses = state.pair_consecutive_losses.get(pair, 0)
                g_losses = state.global_consecutive_losses

                # 1. Принудительная смена пары после 2-х минусов подряд на одной паре
                if p_losses >= 2:
                    logger.warning(
                        f"⚠️ [РОТАЦИЯ] На паре {pair} получено {p_losses} минуса подряд! "
                        f"Принудительная смена пары перед следующим шагом."
                    )
                    state.pair_consecutive_losses[pair] = 0
                    state.mark_bad_pair(pair, minutes=10)
                    state.change_pair(reason=f"2 минуса подряд на {pair}")

                # 2. Глобальная пауза при 4-х минусах подряд
                max_consec_losses = int(CFG.get("pause_after_consecutive_losses", 4))
                pause_min = float(CFG.get("pause_duration_minutes", 30))
                if max_consec_losses > 0 and g_losses >= max_consec_losses:
                    pause_sec = int(pause_min * 60)
                    logger.critical(
                        f"\n🛑 CRITICAL: {g_losses} УБЫТКОВ ПОДРЯД (GLOBAL) — "
                        f"ПАУЗА НА {pause_min:.0f} МИНУТ ({pause_sec} сек)..."
                    )
                    state.global_consecutive_losses = 0
                    if stopper and hasattr(stopper, "sleep"):
                        await stopper.sleep(pause_sec)
                    else:
                        await asyncio.sleep(pause_sec)
                    logger.info(f"▶ Возобновление торговли после глобальной паузы {pause_min:.0f} мин\n")

            if state.adaptive_step > _max_steps:
                logger.warning(
                    f"💀 [ADAPTIVE] СТЕК ПРЕВЫСИЛ {_max_steps} ШАГОВ! СЕРИЯ ПРОИГРАНА. "
                    f"Сделок: {state.adaptive_series_trades}, Фиксация убытка: -${abs(state.adaptive_series_pnl):.2f} | Сброс на Шаг 1 (${_start_bet:.2f})"
                )
                state.adaptive_step = 1
                state.adaptive_bet = _start_bet
                state.adaptive_series_pnl = 0.0
                state.adaptive_series_trades = 0
                return False
            else:
                # 3. Сброс ставки к $1.00 при шаге > reset_bet_after_losses
                if _reset_bet_after > 0 and state.adaptive_step > _reset_bet_after:
                    state.adaptive_bet = _start_bet
                    logger.warning(
                        f"❌ [ADAPTIVE] LOSS (-${loss_amount:.2f}) | Шаг {old_step} → {state.adaptive_step} "
                        f"(> {_reset_bet_after} минусов в серии) — СБРОС СТАВКИ к ${_start_bet:.2f}! | "
                        f"След. ставка: ${state.adaptive_bet:.2f} | Серия PnL: ${state.adaptive_series_pnl:+.2f}"
                    )
                else:
                    state.adaptive_bet = round(_start_bet * (_mult ** (state.adaptive_step - 1)), 2)
                    logger.info(
                        f"❌ [ADAPTIVE] LOSS (-${loss_amount:.2f}) | Подъём стека: {old_step} → {state.adaptive_step} | "
                        f"След. ставка: ${state.adaptive_bet:.2f} | Серия PnL: ${state.adaptive_series_pnl:+.2f}"
                    )
                return None

    # -----------------------------------------------------------------
    # [DeepSeek / Исходный код: Классический мартингейл]
    # RU: Классическая серия Мартингейла со ступенями догона
    # EN: Classic Martingale sequence with configured multiplier steps
    # -----------------------------------------------------------------
    steps = get_martingale_steps(B_start, double_mode=getattr(state, "double_mode_active", False))
    if state is not None:
        state.last_steps = steps

    raw_steps = CFG.get("analysis_steps", [1, 2, 3, 4, 5, 6, 7])
    if isinstance(raw_steps, str):
        if raw_steps.strip().lower() == "all":
            analysis_steps = list(range(1, len(steps) + 1))
        else:
            analysis_steps = [int(float(x.strip())) for x in raw_steps.split(",") if x.strip().replace(".", "", 1).isdigit()]
    elif isinstance(raw_steps, list):
        analysis_steps = [int(float(x)) for x in raw_steps if str(x).replace(".", "", 1).isdigit()]
    else:
        analysis_steps = [1, 2, 3, 4, 5, 6, 7]

    direction_str = "ВВЕРХ ⬆️ (CALL)" if signal == "CALL" else "ВНИЗ ⬇️ (PUT)"
    logger.info(f"\n🎬 СЕРИЯ {direction_str} на {pair} | Баланс до = ${B_start:.2f}")
    logger.info(f"   Ступени: {steps} | Анализ на: {analysis_steps}")

    if state is not None:
        state.last_signal = signal

    current_pair = pair
    current_entry = float(entry_price) if isinstance(entry_price, (int, float)) else 0.0
    delta = 0.0

    for i in range(len(steps)):
        step_num = i + 1
        if stopper.requested():
            return False

        if state is not None and getattr(state, "last_signal", None):
            signal = state.last_signal

        if step_num in analysis_steps and step_num > 1:
            logger.info(f"   🔍 ШАГ {step_num}: АНАЛИЗ")
            res = await _open_step_analysis(client, current_pair, signal, current_entry, steps, stopper, state, step_idx=i)
            current_pair, deal, current_entry = res
        else:
            logger.info(f"   🔄 ШАГ {step_num}: ДОГОН")
            res = await _open_step_chase(client, current_pair, signal, steps, stopper, state, current_entry, step_idx=i)
            current_pair, deal = res

        if deal is None:
            if step_num == 1:
                logger.info("❌ 1-я не открыта (payout/отмена) — пропуск без фиксации минуса")
                if state is not None:
                    state.on_skip()
                return "SKIPPED"
            else:
                logger.info(f"❌ {step_num}-я не открыта — серия закрыта")
                return False

        await _wait_close(deal, stopper, state, client)
        if stopper.requested():
            return False

        try:
            from market_data import clear_candles_cache
            clear_candles_cache(current_pair)
        except Exception:
            pass

        try:
            B_now = float(await client.balance())
        except Exception:
            return False

        delta = B_now - B_start
        logger.info(f"🏁 Итог 1..{step_num}: ${B_start:.2f} → ${B_now:.2f} (Δ {delta:+.2f})")

        is_win = deal.get("is_win")
        is_tie = deal.get("is_tie", False)
        if is_win is None and not is_tie:
            if abs(delta) < 0.01:
                is_tie = True
                is_win = False
            elif delta > 0:
                is_win = True
            else:
                is_win = False

        if state is not None:
            state.record_trade(is_win=is_win, attempt=step_num, is_tie=is_tie, pair=current_pair)
            state.last_delta = delta

        # RU: Проверка Take Profit внутри классической серии
        if state is not None and getattr(state, "start_balance", 0.0) > 0:
            tp_target, _ = calc_take_profit_target(state.start_balance, CFG)
            if tp_target is not None and (B_now - state.start_balance) >= tp_target:
                logger.info(
                    f"🎯 [TAKE PROFIT] Цель достигнута на шаге {step_num} классической серии! "
                    f"Баланс: ${B_now:.2f}, PnL: +${B_now - state.start_balance:.2f} (цель +${tp_target:.2f})"
                )
                return True

        if is_win or delta > 0:
            if state is not None:
                if current_pair in state.pair_consecutive_losses:
                    state.pair_consecutive_losses[current_pair] = 0
                state.global_consecutive_losses = 0
            return True
        elif is_tie:
            logger.info(f"🟡 [CLASSIC] Ничья (возврат) на шаге {step_num}")
            return None
        else:
            if state is not None:
                # ВАЖНО: state.record_trade() уже учёл этот убыток. Никаких повторных инкрементов!
                p_losses = state.pair_consecutive_losses.get(current_pair, 0)
                g_losses = state.global_consecutive_losses

                # 1. Принудительная смена пары после 2-х минусов подряд на одной паре
                if p_losses >= 2:
                    logger.warning(
                        f"⚠️ [РОТАЦИЯ] На паре {current_pair} получено {p_losses} минуса подряд! "
                        f"Принудительная смена пары на следующем шаге."
                    )
                    state.pair_consecutive_losses[current_pair] = 0
                    state.mark_bad_pair(current_pair, minutes=10)
                    state.change_pair(reason=f"2 минуса подряд на {current_pair}")
                    current_pair = state.current_pair()

                # 2. Глобальная пауза при 4-х минусах подряд
                max_consec_losses = int(CFG.get("pause_after_consecutive_losses", 4))
                pause_min = float(CFG.get("pause_duration_minutes", 30))
                if max_consec_losses > 0 and g_losses >= max_consec_losses:
                    pause_sec = int(pause_min * 60)
                    logger.critical(
                        f"\n🛑 CRITICAL: {g_losses} УБЫТКОВ ПОДРЯД (GLOBAL) — "
                        f"ПАУЗА НА {pause_min:.0f} МИНУТ ({pause_sec} сек)..."
                    )
                    state.global_consecutive_losses = 0
                    if stopper and hasattr(stopper, "sleep"):
                        await stopper.sleep(pause_sec)
                    else:
                        await asyncio.sleep(pause_sec)
                    logger.info(f"▶ Возобновление торговли после глобальной паузы {pause_min:.0f} мин\n")

    if state is not None:
        state.last_delta = delta
    return False


# =====================================================================
# [DeepSeek / Исходный код: Режим усреднения]
# RU: Серия усреднения цены внутри формирующейся 1м свечи.
# EN: Intra-bar price averaging series within live 1m forming candle.
# =====================================================================
async def run_averaging_series(client, pair: str, signal: str, stopper: StopChecker, state, entry_price: float = 0) -> bool:
    try:
        B_start = await _safe_get_balance(client)
    except Exception as e:
        logger.error(f"Не удалось получить баланс: {e}")
        return False

    steps_calc = get_martingale_steps(B_start)
    bet = steps_calc[0] if steps_calc else 1.0
    logger.info(f"   Ставка (1% от ${B_start:.2f}): ${bet:.2f}")

    step_sec = CFG.get("averaging_step_sec", 10)
    max_steps = CFG.get("averaging_max_steps", 4)
    direction_str = "ВВЕРХ ⬆ (CALL)" if signal == "CALL" else "ВНИЗ ⬇ (PUT)"

    logger.info(f"\n🎬 УСРЕДНЕНИЕ {direction_str} на {pair} | Баланс до = ${B_start:.2f}")
    logger.info(f"   Ставка: ${bet:.2f} × {max_steps} (макс риск ${bet*max_steps:.2f})")

    deals = []
    trade_ids = []

    if CFG.get("wait_candle_start_enabled", False):
        logger.info("   ⏱ Ожидание начала 1м свечи...")
        if not await _wait_candle_start(stopper, max_sec=CFG.get("candle_start_max_sec", 8)):
            logger.warning("   ⚠ Не дождались свечи — стоп")
            return False

    deal = await _open_deal_raw(client, pair, 0, signal, [bet], stopper, entry_price, state)
    if deal is None:
        logger.warning("   ⚠ Не удалось открыть 1-ю — пропуск без минуса")
        if state is not None:
            state.on_skip()
        return "SKIPPED"
    deals.append(deal)
    trade_ids.append(deal["id"])
    logger.info(f"   📈 [1/{max_steps}] Открыл ${bet:.2f} {direction_str}")

    for step in range(1, max_steps):
        if stopper.requested():
            break

        await stopper.sleep(step_sec)

        try:
            opened = await client.opened_deals()
        except Exception as e:
            logger.warning(f"   ⚠ Ошибка get_opened_deals: {e} — пропускаю шаг")
            continue

        last_deal = deals[-1]
        entry = last_deal["entry"]

        try:
            price_check = await asyncio.wait_for(get_current_price(client, pair), timeout=5.0)
        except asyncio.TimeoutError:
            logger.warning("   ⚠ Таймаут get_current_price (5 сек)")
            price_check = None
        if price_check is None:
            try:
                price_check = await asyncio.wait_for(get_current_price_from_forming_candle(client, pair), timeout=5.0)
            except asyncio.TimeoutError:
                logger.warning("   ⚠ Таймаут forming (5 сек)")
                price_check = None

        if price_check is None:
            logger.warning("   ⚠ Цена не получена — пропускаю шаг")
            continue

        if signal == "CALL":
            in_loss = price_check < entry
        else:
            in_loss = price_check > entry

        logger.info(f"   [CHECK] step={step+1}/{max_steps} | price={price_check:.5f} (entry={entry:.5f}) | in_loss={in_loss}")

        if in_loss:
            logger.info(f"   ❌ Цена против нас — открываю {step+1}-ю")
            new_entry = price_check if price_check is not None else entry_price
            new_deal = await _open_deal_raw(client, pair, 0, signal, [bet], stopper, new_entry, state)
            if new_deal is None:
                logger.warning(f"   ⚠ Не удалось открыть {step+1}-ю — стоп")
                break
            deals.append(new_deal)
            trade_ids.append(new_deal["id"])
            logger.info(f"   📈 [{step+1}/{max_steps}] Открыл ${bet:.2f} {direction_str}")
        else:
            logger.info("   ✅ Цена в нашу сторону — ЖДЁМ")

    if deals:
        await _wait_close(deals[-1], stopper, state, client)

    try:
        B_final = await _safe_get_balance(client)
    except Exception:
        return False

    delta = B_final - B_start
    if state is not None:
        state.last_delta = delta

    if delta > 0:
        logger.info(f"✅ УСРЕДНЕНИЕ ПЛЮС (Δ {delta:+.2f})")
        return True
    else:
        logger.info(f"❌ УСРЕДНЕНИЕ МИНУС (Δ {delta:+.2f})")
        return False
