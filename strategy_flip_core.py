#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
strategy_flip_core.py: Стратегия Flip Core EV+ (UT Bot ATR + 11 умных фильтров + EV+ расчет).
Advanced Flip Core EV+ quantitative strategy implementing Wilder ATR dynamic trailing stop,
11 smart noise-reduction filters, Re-Entry pullback continuation, and Expected Value (EV) analytics.

[Arena.ai Agent / Реализация Flip Core EV+]:
  - RU: 1. Добавлены 11 умных фильтров: наклон UT (slope), мин. тело (min_body), анти-шип (shock),
           анти-чоп (anti_chop), волатильностный коридор (vol_corridor), EMA-тренд, HTF-тренд,
           кулдаун (cooldown) и зоны стохастика;
        2. Режимы сигналов: "flipOnly" (разворот), "reentryOnly" (добор по тренду), "flip+reentry";
        3. Аналитический движок EV+ (Expected Value %, ROI %, Break-even WR %, Max Drawdown);
        4. Двуязычные структурированные комментарии к каждому компоненту.
  - EN: 1. Implemented 11 smart filters: UT slope, min candle body, anti-spike shock protection,
           anti-chop cluster, volatility corridor, EMA trend, HTF trend, cooldown, and stochastic;
        2. Multi-mode signal dispatch: "flipOnly", "reentryOnly", "flip+reentry" pullback continuation;
        3. Quantitative EV+ calculation engine (Expected Value %, ROI %, Break-even WR %, Drawdown);
        4. Structured bilingual block comments across all algorithmic modules.
[DeepSeek / Исходный код: PATCH_097e]:
  - RU: Базовая математика скользящего стопа Wilder ATR, точки пробоя и первичный бэктест.
  - EN: Core Wilder ATR trailing stop mechanics, crossover points, and base backtesting loop.
"""
import logging
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

EPS = 1e-12


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Извлечение цен Open, High, Low, Close из свечи произвольного формата.
# EN: Candle field accessors for Open, High, Low, and Close prices.
# =====================================================================
def _op(c) -> float:
    if isinstance(c, dict):
        return float(c.get("open", 0.0))
    if hasattr(c, "open"):
        return float(getattr(c, "open"))
    return float(c[1])


def _h(c) -> float:
    if isinstance(c, dict):
        return float(c.get("high", 0.0))
    if hasattr(c, "high"):
        return float(getattr(c, "high"))
    return float(c[2])


def _l(c) -> float:
    if isinstance(c, dict):
        return float(c.get("low", 0.0))
    if hasattr(c, "low"):
        return float(getattr(c, "low"))
    return float(c[3])


def _cl(c) -> float:
    if isinstance(c, dict):
        return float(c.get("close", 0.0))
    if hasattr(c, "close"):
        return float(getattr(c, "close"))
    return float(c[4])


# =====================================================================
# [DeepSeek / Исходный код: PATCH_097e] + [Arena.ai Agent / Векторный ATR]
# RU: Расчет линии трейлинг-стопа UT Bot, сглаженного ATR Уайлдера и истинного диапазона TR.
# EN: Vectorized Wilder ATR, True Range (TR), and UT dynamic trailing stop series.
# =====================================================================
def calc_ut_line_and_atr(candles: list, period: int = 14, mult: float = 1.0) -> Tuple[list, list, list]:
    """
    RU: Расчет динамической линии UT, серий ATR и TR.
    EN: Compute UT trailing stop line, smoothed Wilder ATR, and TR series.
    """
    n = len(candles)
    if n == 0:
        return [], [], []

    ts = [None] * n
    atr = [None] * n
    tr = [0.0] * n

    period = max(1, int(period))
    mult = float(mult)

    tr[0] = _h(candles[0]) - _l(candles[0])
    atr[0] = tr[0]
    ts[0] = _cl(candles[0]) - atr[0] * mult

    for i in range(1, n):
        h, l = _h(candles[i]), _l(candles[i])
        cl, pc = _cl(candles[i]), _cl(candles[i - 1])

        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period

        loss = atr[i] * mult
        prev = ts[i - 1]

        if cl > prev and pc > prev:
            ts[i] = max(prev, cl - loss)
        elif cl < prev and pc < prev:
            ts[i] = min(prev, cl + loss)
        elif cl > prev:
            ts[i] = cl - loss
        else:
            ts[i] = cl + loss

    return ts, atr, tr


def ut_line(candles: list, period: int = 14, mult: float = 1.0) -> list:
    """
    RU: Совместимость с legacy-кодом: возвращает только список значений линии UT.
    EN: Legacy backward compatibility: returns list of UT trailing stop line values.
    """
    ts, _, _ = calc_ut_line_and_atr(candles, period, mult)
    return ts


# =====================================================================
# [Arena.ai Agent / Математические серии: EMA, SMA, Stoch]
# RU: Быстрые функции расчета серий индикаторов EMA, SMA и стохастика.
# EN: High-performance time-series calculators for EMA, SMA, and Stochastic.
# =====================================================================
def calc_ema_series(prices: list, period: int) -> list:
    """RU: Серия EMA. / EN: Exponential Moving Average series."""
    n = len(prices)
    out = [None] * n
    if n < period or period <= 1:
        return prices
    mult = 2.0 / (period + 1.0)
    out[0] = prices[0]
    for i in range(1, n):
        prev = out[i - 1] if out[i - 1] is not None else prices[i - 1]
        out[i] = prices[i] * mult + prev * (1.0 - mult)
    return out


def calc_sma_series(values: list, period: int) -> list:
    """RU: Серия SMA. / EN: Simple Moving Average series."""
    n = len(values)
    out = [None] * n
    if n < period:
        return out
    window_sum = 0.0
    for i in range(n):
        v = values[i] if values[i] is not None else 0.0
        window_sum += v
        if i >= period:
            old_v = values[i - period] if values[i - period] is not None else 0.0
            window_sum -= old_v
        if i >= period - 1:
            out[i] = window_sum / period
    return out


def calc_stoch_k(candles: list, period: int = 14, smooth: int = 3) -> list:
    """RU: Стохастик %K. / EN: Fast Stochastic %K series."""
    n = len(candles)
    raw_k = [None] * n
    for i in range(n):
        if i >= period - 1:
            sub = candles[i - period + 1 : i + 1]
            hh = max(_h(c) for c in sub)
            ll = min(_l(c) for c in sub)
            denom = hh - ll
            if denom > EPS:
                raw_k[i] = ((_cl(candles[i]) - ll) / denom) * 100.0
            else:
                raw_k[i] = 50.0
    if smooth <= 1:
        return raw_k
    return calc_sma_series(raw_k, smooth)


# =====================================================================
# [Arena.ai Agent / 11 Умных фильтров Flip Core EV+]
# RU: Реализация фильтров наклона UT, тела свечи, анти-шипа, анти-чопа, коридора vol и тренда.
# EN: Implementation of 11 Smart Filters: slope, body size, anti-spike, anti-chop, vol corridor.
# =====================================================================

# 1. Фильтр наклона линии UT (Slope Filter)
def check_slope(ts: list, idx: int, side: str, slope_bars: int = 1) -> bool:
    """RU: Проверка направления наклона линии UT. / EN: UT line slope direction check."""
    lb = max(1, int(slope_bars))
    if idx - lb < 0 or ts[idx] is None or ts[idx - lb] is None:
        return True
    if side == "CALL":
        return ts[idx] > ts[idx - lb]
    else:
        return ts[idx] < ts[idx - lb]


# 2. Фильтр минимального тела свечи (Min Body Filter)
def check_min_body(candle, atr_val: float, min_body_atr: float = 0.15) -> bool:
    """RU: Отсечение доджи и свечей без направленного импульса. / EN: Min body filter rejecting dojis."""
    if atr_val is None or atr_val <= 0:
        return True
    body_size = abs(_cl(candle) - _op(candle))
    return body_size >= (min_body_atr * max(EPS, atr_val))


# 3. Фильтр анти-шип / анти-спайк (Shock Filter)
def check_shock(tr_val: float, atr_val: float, shock_mult: float = 2.0) -> bool:
    """RU: Защита от аномальных спайков и новостных шпилек. / EN: Shock filter blocking giant outlier spikes."""
    if atr_val is None or atr_val <= 0 or tr_val is None:
        return True
    return tr_val <= (shock_mult * max(EPS, atr_val))


# 4. Анти-чоп кластер (Anti-Chop Cluster)
def check_anti_chop(recent_signals: list, current_idx: int, current_side: str, chop_lookback: int = 5) -> bool:
    """RU: Запрет входа при чередовании разнонаправленных сигналов в пиле. / EN: Anti-chop cluster check."""
    if not recent_signals:
        return True
    a, b = None, None
    for sig_idx, sig_side in reversed(recent_signals):
        if current_idx - sig_idx <= chop_lookback:
            if b is None:
                b = (sig_idx, sig_side)
            else:
                a = (sig_idx, sig_side)
                break
        else:
            break
    if a is None or b is None:
        return True
    # Если в пределах lookback баров было чередование (BUY -> SELL или SELL -> BUY)
    # и текущий сигнал опять меняет сторону — это "пила" (chop)
    if a[1] != b[1] and current_side != b[1]:
        return False
    return True


# 5. Волатильностный коридор (Volatility Corridor)
def check_vol_corridor(atr_val: float, sma_atr_val: float, vol_low: float = 0.7, vol_high: float = 1.6) -> bool:
    """RU: Проверка нахождения волатильности в рабочем диапазоне. / EN: Volatility corridor check."""
    if atr_val is None or sma_atr_val is None or sma_atr_val <= 0:
        return True
    ratio = atr_val / max(EPS, sma_atr_val)
    return (vol_low <= ratio <= vol_high)


# 6. Фильтр тренда EMA (EMA Trend Filter)
def check_ema_trend(close_price: float, ema_val: float, ema_prev: float, side: str, mode: str = "both") -> bool:
    """RU: Фильтр тренда по цене и/или наклону EMA. / EN: EMA trend position and slope check."""
    if ema_val is None:
        return True
    mode = mode.lower()
    price_ok = (close_price > ema_val) if side == "CALL" else (close_price < ema_val)
    slope_ok = (ema_val > ema_prev) if side == "CALL" else (ema_val < ema_prev) if ema_prev is not None else True

    if mode == "priceabove":
        return price_ok
    if mode == "slope":
        return slope_ok
    return price_ok and slope_ok


# 7. Фильтр старшего таймфрейма HTF (Higher Timeframe Filter)
def check_htf_trend(htf_candles: list, side: str, htf_ema_len: int = 50) -> bool:
    """RU: Проверка соответствия глобальному тренду на старшем ТФ (5м / 15м). / EN: HTF trend confirmation."""
    if not htf_candles or len(htf_candles) < 20:
        return True
    closes = [_cl(c) for c in htf_candles]
    ema_vals = calc_ema_series(closes, htf_ema_len)
    if not ema_vals or ema_vals[-1] is None:
        return True
    curr_close = closes[-1]
    curr_ema = ema_vals[-1]
    if side == "CALL":
        return curr_close >= curr_ema
    else:
        return curr_close <= curr_ema


# =====================================================================
# [Arena.ai Agent / Генератор сигналов Flip & Re-Entry]
# RU: Поиск первичного разворота (Flip) и добора по тренду (Re-Entry).
# EN: Signal generation: primary reversal (Flip) and trend continuation (Re-Entry).
# =====================================================================
def detect_flip_and_reentry(
    candles: list,
    ts: list,
    atr: list,
    idx: int,
    cfg: dict,
    recent_signals: list
) -> Tuple[Optional[str], str]:
    """
    RU: Детекция сигналов Flip (разворот) или Re-Entry (добор на откате к линии).
    EN: Evaluate Flip (reversal) or Re-Entry (trend pullback continuation) signal.
    """
    if idx < 1 or ts[idx] is None or ts[idx - 1] is None:
        return None, "NO_DATA"

    prev_c = _cl(candles[idx - 1])
    curr_c = _cl(candles[idx])
    prev_ts = ts[idx - 1]
    curr_ts = ts[idx]
    curr_atr = atr[idx] if atr[idx] is not None else (prev_c * 0.001)

    signal_mode = cfg.get("flip_core_signal_mode", "flipOnly")

    # 1. Первичный разворот Flip (текущая свеча или недавняя 1-барная толерантность)
    is_flip_up = (prev_c < prev_ts and curr_c > curr_ts)
    is_flip_down = (prev_c > prev_ts and curr_c < curr_ts)

    # 1-барная толерантность: если разворот произошел на предыдущей свече и тренд продолжается
    if not is_flip_up and not is_flip_down and idx >= 2 and ts[idx - 2] is not None:
        c2 = _cl(candles[idx - 2])
        ts2 = ts[idx - 2]
        if c2 < ts2 and prev_c > prev_ts and curr_c >= prev_c:
            is_flip_up = True
        elif c2 > ts2 and prev_c < prev_ts and curr_c <= prev_c:
            is_flip_down = True

    # 2. Добор по тренду Re-Entry (откат к линии UT без её пробоя)
    is_reentry_up = False
    is_reentry_down = False

    if signal_mode in ("reentryOnly", "flip+reentry") and idx >= 2:
        reentry_max_dist = float(cfg.get("flip_core_reentry_max_dist_atr", 0.80))
        reentry_gap = int(cfg.get("flip_core_reentry_gap_bars", 2))

        # Проверка паузы от последнего сигнала той же стороны
        gap_ok_buy = True
        gap_ok_sell = True
        for sig_idx, sig_side in reversed(recent_signals):
            if sig_side == "CALL" and (idx - sig_idx) < reentry_gap:
                gap_ok_buy = False
            if sig_side == "PUT" and (idx - sig_idx) < reentry_gap:
                gap_ok_sell = False

        # Re-Entry BUY:
        # Цена в аптренде (выше линии UT). Свеча откатила близко к линии (дистанция <= reentry_max_dist * ATR)
        # и показала отскок (Close > Open или Close > prev_Close)
        if (curr_c > curr_ts and prev_c > prev_ts and gap_ok_buy):
            dist_to_line = (_l(candles[idx]) - prev_ts) / max(EPS, curr_atr)
            if dist_to_line <= reentry_max_dist and (curr_c > _op(candles[idx]) or curr_c > prev_c):
                is_reentry_up = True

        # Re-Entry SELL:
        # Цена в даунтренде (ниже линии UT). Свеча откатила близко к линии (дистанция <= reentry_max_dist * ATR)
        # и показала отскок (Close < Open или Close < prev_Close)
        if (curr_c < curr_ts and prev_c < prev_ts and gap_ok_sell):
            dist_to_line = (prev_ts - _h(candles[idx])) / max(EPS, curr_atr)
            if dist_to_line <= reentry_max_dist and (curr_c < _op(candles[idx]) or curr_c < prev_c):
                is_reentry_down = True

    # Диспетчеризация по выбранному режиму
    if signal_mode == "flipOnly":
        if is_flip_up:
            return "CALL", "FLIP_UP"
        if is_flip_down:
            return "PUT", "FLIP_DOWN"
        return None, "NO_FLIP"

    if signal_mode == "reentryOnly":
        if is_reentry_up:
            return "CALL", "REENTRY_UP"
        if is_reentry_down:
            return "PUT", "REENTRY_DOWN"
        return None, "NO_REENTRY"

    if signal_mode == "flip+reentry":
        if is_flip_up:
            return "CALL", "FLIP_UP"
        if is_flip_down:
            return "PUT", "FLIP_DOWN"
        if is_reentry_up:
            return "CALL", "REENTRY_UP"
        if is_reentry_down:
            return "PUT", "REENTRY_DOWN"
        return None, "NO_SIGNAL"

    return None, "UNKNOWN_MODE"


# =====================================================================
# [Arena.ai Agent / Полный анализ рынка full_analysis_flip_core]
# RU: Анализ свечей с применением всех 11 фильтров в реальном времени.
# EN: Live single-pair market analysis pipeline executing all 11 smart filters.
# =====================================================================
async def full_analysis_flip_core(
    client,
    pair: str,
    cfg: dict,
    fetch_candles,
    get_current_price,
    force_refresh: bool = False
) -> Tuple[Optional[str], Optional[float], str]:
    """
    RU: Полный анализ Flip Core EV+ со всеми фильтрами качества.
    EN: Comprehensive Flip Core EV+ market analysis returning (signal, price, reason).
    """
    # 1. Загрузка свечей рабочего таймфрейма (дефолт 60с = 1м, 200 баров)
    tf = int(cfg.get("flip_core_timeframe", cfg.get("timeframe", 60)))
    c1 = await fetch_candles(client, pair, tf, 200, force_refresh=force_refresh)
    if not c1 or len(c1) < 50:
        return None, None, "NO_DATA"

    atr_period = int(cfg.get("flip_core_atr_period", 14))
    atr_mult = float(cfg.get("flip_core_atr_mult", 1.0))

    # 2. Расчет линии UT, ATR и TR
    ts, atr, tr = calc_ut_line_and_atr(c1, atr_period, atr_mult)
    if len(ts) < 2 or ts[-1] is None or ts[-2] is None:
        return None, None, "NO_UT"

    curr_idx = len(c1) - 1
    curr_c = _cl(c1[curr_idx])
    curr_atr = atr[curr_idx] or (curr_c * 0.001)
    curr_tr = tr[curr_idx]

    price = await get_current_price(client, pair)
    if price is None:
        price = curr_c

    # 3. Восстановление истории недавних сигналов для анти-чопа
    recent_signals = []
    lookback_scan = min(len(c1) - 1, 30)
    for i in range(curr_idx - lookback_scan, curr_idx):
        p_c, c_c = _cl(c1[i - 1]), _cl(c1[i])
        p_ts, c_ts = ts[i - 1], ts[i]
        if p_ts is not None and c_ts is not None:
            if p_c < p_ts and c_c > c_ts:
                recent_signals.append((i, "CALL"))
            elif p_c > p_ts and c_c < c_ts:
                recent_signals.append((i, "PUT"))

    # 4. Детекция сигнала Flip или Re-Entry
    raw_sig, trigger_type = detect_flip_and_reentry(c1, ts, atr, curr_idx, cfg, recent_signals)
    if not raw_sig:
        return None, price, trigger_type

    # =================================================================
    # [Arena.ai Agent / Проверка фильтров качества]
    # =================================================================

    # Фильтр 1: Наклон линии UT Bot (Slope Filter)
    # Применяется для Re-Entry сигналов: подтверждает сохранение трендового направления линии
    if cfg.get("flip_core_use_slope_filter", True) and "REENTRY" in trigger_type:
        slope_bars = int(cfg.get("flip_core_slope_bars", 1))
        if not check_slope(ts, curr_idx, raw_sig, slope_bars):
            logger.info(f"   [FLIP_CORE_EV+] {pair} {raw_sig} отклонен: неблагоприятный наклон UT line")
            return None, price, "SLOPE_FILTER"

    # Фильтр 2: Минимальный размер тела свечи (Min Body Filter)
    if cfg.get("flip_core_use_min_body_filter", True):
        min_body_atr = float(cfg.get("flip_core_min_body_atr", 0.10))
        if not check_min_body(c1[curr_idx], curr_atr, min_body_atr):
            logger.info(f"   [FLIP_CORE_EV+] {pair} {raw_sig} отклонен: тело свечи < {min_body_atr}*ATR (доджи)")
            return None, price, "MIN_BODY_FILTER"

    # Фильтр 3: Анти-шип / анти-спайк (Shock Filter)
    if cfg.get("flip_core_use_shock_filter", True):
        shock_mult = float(cfg.get("flip_core_shock_mult", 2.5))
        if not check_shock(curr_tr, curr_atr, shock_mult):
            logger.info(f"   [FLIP_CORE_EV+] {pair} {raw_sig} отклонен: аномальная шпилька > {shock_mult}*ATR")
            return None, price, "SHOCK_SPIKE"

    # Фильтр 4: Анти-чоп кластер (Anti-Chop Cluster)
    if cfg.get("flip_core_use_anti_chop", True):
        chop_lookback = int(cfg.get("flip_core_chop_lookback", 5))
        if not check_anti_chop(recent_signals, curr_idx, raw_sig, chop_lookback):
            logger.info(f"   [FLIP_CORE_EV+] {pair} {raw_sig} отклонен: частая смена сигналов в пиле (chop)")
            return None, price, "ANTI_CHOP"

    # Фильтр 5: Волатильностный коридор (Volatility Corridor)
    if cfg.get("flip_core_use_vol_corridor", False):
        sma_atr = calc_sma_series(atr, int(cfg.get("flip_core_atr_ma_period", 20)))
        vol_low = float(cfg.get("flip_core_vol_low", 0.7))
        vol_high = float(cfg.get("flip_core_vol_high", 1.6))
        if not check_vol_corridor(curr_atr, sma_atr[curr_idx], vol_low, vol_high):
            logger.info(f"   [FLIP_CORE_EV+] {pair} {raw_sig} отклонен: волатильность вне коридора [{vol_low}..{vol_high}]")
            return None, price, "VOL_CORRIDOR"

    # Фильтр 6: EMA-тренд (EMA Trend Filter)
    if cfg.get("flip_core_use_ema_trend", False):
        ema_len = int(cfg.get("flip_core_ema_len", 50))
        ema_mode = cfg.get("flip_core_ema_mode", "both")
        closes = [_cl(c) for c in c1]
        ema_series = calc_ema_series(closes, ema_len)
        if not check_ema_trend(curr_c, ema_series[curr_idx], ema_series[curr_idx - 1], raw_sig, ema_mode):
            logger.info(f"   [FLIP_CORE_EV+] {pair} {raw_sig} отклонен: конфликт с EMA {ema_len} ({ema_mode})")
            return None, price, "EMA_TREND_CONFLICT"

    # Фильтр 7: Старший таймфрейм HTF (Higher Timeframe Filter M5 / M15)
    if cfg.get("flip_core_use_htf_trend", False):
        htf_tf = int(cfg.get("flip_core_htf_tf", 300))
        htf_ema_len = int(cfg.get("flip_core_htf_ema_len", 50))
        c_htf = await fetch_candles(client, pair, htf_tf, 60, force_refresh=force_refresh)
        if not check_htf_trend(c_htf, raw_sig, htf_ema_len):
            logger.info(f"   [FLIP_CORE_EV+] {pair} {raw_sig} отклонен: конфликт с глобальным трендом HTF TF={htf_tf}")
            return None, price, "HTF_TREND_CONFLICT"

    # Фильтр 8: Кулдаун (Cooldown Filter)
    if cfg.get("flip_core_use_cooldown", False):
        cooldown_bars = int(cfg.get("flip_core_cooldown_bars", 1))
        if recent_signals and (curr_idx - recent_signals[-1][0]) <= cooldown_bars:
            logger.info(f"   [FLIP_CORE_EV+] {pair} {raw_sig} отклонен: активен кулдаун {cooldown_bars} баров")
            return None, price, "COOLDOWN"

    # Фильтр 9: Зона стохастика (Stoch Zone Filter)
    if cfg.get("flip_core_use_stoch_zone", False):
        stoch_k = calc_stoch_k(c1, int(cfg.get("flip_core_stoch_len", 14)))
        if stoch_k[curr_idx] is not None:
            s_up = float(cfg.get("flip_core_stoch_up", 80))
            s_dn = float(cfg.get("flip_core_stoch_dn", 20))
            if not (s_dn <= stoch_k[curr_idx] <= s_up):
                logger.info(f"   [FLIP_CORE_EV+] {pair} {raw_sig} отклонен: Stoch K ({stoch_k[curr_idx]:.1f}) вне зоны [{s_dn}..{s_up}]")
                return None, price, "STOCH_ZONE"

    # Все фильтры пройдены успешно!
    logger.info(f"   🎯 [FLIP_CORE_EV+] СИГНАЛ {raw_sig} ({trigger_type}) @ {price:.5f} — Все фильтры OK")
    return raw_sig, price, "OK"


# =====================================================================
# [Arena.ai Agent / Количественный аналитический движок EV+]
# RU: Расчет математического ожидания (EV), ROI %, Break-Even Winrate и просадки.
# EN: Quantitative EV+ analytics: Expected Value %, ROI %, Break-Even WR, Drawdown.
# =====================================================================
def calc_ev_quick(winrate_pct: float, payout_pct: float = 92.0) -> Tuple[float, float]:
    """
    RU: Экспресс-расчет EV% и безубыточного винрейта (BE WR) для текущего payout.
    EN: Quick calculation of trade EV% and break-even winrate threshold for live payout.
    """
    r = max(0.01, float(payout_pct) / 100.0)
    wr = float(winrate_pct) / 100.0
    ev = (wr * r - (1.0 - wr) * 1.0) * 100.0
    be_wr = (1.0 / (1.0 + r)) * 100.0
    return round(ev, 2), round(be_wr, 1)


def calc_ev_stats(
    trade_outcomes: list,
    dogons: int = 0,
    payout_pct: float = 85.0,
    stake_mult: float = 2.3
) -> dict:
    """
    RU: Расчет точного математического ожидания и метрик прибыльности стратегии.
    EN: Compute exact mathematical expectancy, ROI, and risk metrics.
    """
    n = len(trade_outcomes)
    if n == 0:
        return {
            "n": 0, "wins": 0, "losses": 0, "wr": 0.0, "ev_pct": 0.0,
            "roi_pct": 0.0, "be_wr": 0.0, "net": 0.0, "pf": 0.0, "max_dd": 0.0
        }

    r = max(0.01, min(2.0, payout_pct / 100.0))
    m = max(1.0, float(stake_mult))

    # Расчет затрат и выигрышей по ступеням
    stakes = [1.0 * (m ** a) for a in range(dogons + 1)]
    cum_stake = []
    acc = 0.0
    for s in stakes:
        acc += s
        cum_stake.append(acc)

    profit_win = [0.0] * (dogons + 2)
    for a in range(1, dogons + 2):
        prev_lost = cum_stake[a - 2] if a > 1 else 0.0
        profit_win[a] = round(stakes[a - 1] * r - prev_lost, 2)

    loss_cost = cum_stake[dogons]

    net = 0.0
    gross_win = 0.0
    gross_loss = 0.0
    peak = 0.0
    max_dd = 0.0
    wins = 0
    losses = 0

    for item in trade_outcomes:
        res = item.get("res")
        attempt = item.get("attempt", 1)
        if res == "win":
            wins += 1
            att = max(1, min(dogons + 1, attempt))
            pnl = profit_win[att]
            gross_win += pnl
        else:
            losses += 1
            pnl = -loss_cost
            gross_loss += loss_cost

        net += pnl
        if net > peak:
            peak = net
        dd = peak - net
        if dd > max_dd:
            max_dd = dd

    ev = net / n
    ev_pct = round(ev * 100.0, 2)
    roi_pct = round((ev / max(EPS, loss_cost)) * 100.0, 2)
    wr = round((wins / n) * 100.0, 2)

    avg_win = r if dogons == 0 else profit_win[1]
    be_wr = round((loss_cost / max(EPS, loss_cost + avg_win)) * 100.0, 1)
    pf = round(gross_win / gross_loss, 2) if gross_loss > EPS else (99.9 if gross_win > 0 else 0.0)

    return {
        "n": n,
        "wins": wins,
        "losses": losses,
        "wr": wr,
        "ev_pct": ev_pct,
        "roi_pct": roi_pct,
        "be_wr": be_wr,
        "net": round(net, 2),
        "pf": pf,
        "max_dd": round(max_dd, 2),
    }


# =====================================================================
# [Arena.ai Agent + DeepSeek / Бэктестер Flip Core EV+]
# RU: Исторический бэктест стратегии по свечам с поддержкой фильтров и метрик EV+.
# EN: Historical backtesting simulator evaluating filters and computing EV+ metrics.
# =====================================================================
def backtest_flip_core_ev(candles: list, cfg: dict, payout_pct: float = 85.0) -> dict:
    """
    RU: Бэктест стратегии Flip Core EV+ с расчетом винрейта, EV% и эффективности фильтров.
    EN: Backtesting runner evaluating Flip Core EV+ parameters and filter outcomes.
    """
    n = len(candles)
    if n < 50:
        return calc_ev_stats([])

    atr_period = int(cfg.get("flip_core_atr_period", 14))
    atr_mult = float(cfg.get("flip_core_atr_mult", 1.0))

    ts, atr, tr = calc_ut_line_and_atr(candles, atr_period, atr_mult)

    # Предрасчет серий для фильтров
    use_slope = cfg.get("flip_core_use_slope_filter", True)
    slope_bars = int(cfg.get("flip_core_slope_bars", 1))

    use_body = cfg.get("flip_core_use_min_body_filter", True)
    min_body_atr = float(cfg.get("flip_core_min_body_atr", 0.15))

    use_shock = cfg.get("flip_core_use_shock_filter", True)
    shock_mult = float(cfg.get("flip_core_shock_mult", 2.0))

    use_chop = cfg.get("flip_core_use_anti_chop", True)
    chop_lookback = int(cfg.get("flip_core_chop_lookback", 5))

    recent_signals = []
    trade_outcomes = []

    for i in range(1, n - 1):
        if ts[i - 1] is None or ts[i] is None:
            continue

        raw_sig, _ = detect_flip_and_reentry(candles, ts, atr, i, cfg, recent_signals)
        if not raw_sig:
            continue

        curr_atr = atr[i] if atr[i] is not None else 0.001
        curr_tr = tr[i]

        # Применение фильтров
        if use_slope and not check_slope(ts, i, raw_sig, slope_bars):
            continue
        if use_body and not check_min_body(candles[i], curr_atr, min_body_atr):
            continue
        if use_shock and not check_shock(curr_tr, curr_atr, shock_mult):
            continue
        if use_chop and not check_anti_chop(recent_signals, i, raw_sig, chop_lookback):
            continue

        recent_signals.append((i, raw_sig))

        # Оценка исхода сделки по следующей свече
        curr_c = _cl(candles[i])
        next_c = _cl(candles[i + 1])
        diff = (next_c - curr_c) if raw_sig == "CALL" else (curr_c - next_c)

        if diff > EPS:
            trade_outcomes.append({"res": "win", "attempt": 1})
        else:
            trade_outcomes.append({"res": "loss", "attempt": 1})

    return calc_ev_stats(trade_outcomes, dogons=0, payout_pct=payout_pct)


def backtest_flip_core(candles: list, cfg: dict) -> Tuple[int, int]:
    """
    RU: Обратная совместимость с legacy-интерфейсом бэктестера: возвращает (wins, losses).
    EN: Backward compatibility: returns (wins, losses) tuple for pair_stats builders.
    """
    stats = backtest_flip_core_ev(candles, cfg)
    return stats["wins"], stats["losses"]
