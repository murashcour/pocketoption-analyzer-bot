# -*- coding: utf-8 -*-
"""
strategy_sr_cci.py: Стратегия S/R + CCI (аналог платформы BinoView) с фильтром ADX и дивергенцией.
BinoView clone strategy: Support/Resistance zone discovery via fractal pivots, CCI-14 triggers,
ADX trend-strength suppression filter, and price-to-CCI divergence validation.

[Arena.ai Agent / Патч: ADX фильтр тренда и дивергенция CCI]:
  - RU: 1. Добавлен фильтр силы тренда ADX (adx <= 25.0): блокировка входов против сильного тренда,
           так как торговля ведется на отскок от зон S/R;
        2. Добавлена проверка бычьей/медвежьей дивергенции цены и CCI (цена делает новый экстремум,
           а CCI — нет), отсеивающая ложные пробои;
        3. Функции calc_adx_series, calc_adx, calc_cci_series, check_divergence;
        4. Синхронизированы логика реального анализа full_analysis_sr_cci и O(N) бэктестера backtest_sr_cci.
  - EN: 1. Implemented ADX trend suppression filter (ADX <= 25.0): prevents entering bounce trades
           against strong directional market trends;
        2. Added Bullish and Bearish Price-to-CCI Divergence detector (price forms new extreme while CCI fails),
           filtering out false breakouts and weak retests;
        3. Efficient O(N) vector calculators: calc_adx_series, calc_cci_series, check_divergence;
        4. Fully synchronized live analysis full_analysis_sr_cci and historical backtest_sr_cci.
[DeepSeek / Исходный код: PATCH_041, PATCH_047, PATCH_051, PATCH_058]:
  - RU: Алгоритм построения зон поддержки/сопротивления, слияние уровней, O(N) бэктестер, 5м EMA фильтр.
  - EN: Fractal pivot zone discovery, ATR zone margin merging, O(N) fast backtester, 5m trend confirmation.
"""
import logging
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Извлечение экстремумов свечи и расчёт вспомогательных индикаторов (ATR, CCI).
# EN: Price field extractors and helper indicator calculators (ATR, CCI).
# =====================================================================
def get_high(c): return c["high"] if isinstance(c, dict) else c[2]
def get_low(c): return c["low"] if isinstance(c, dict) else c[3]
def get_close(c): return c["close"] if isinstance(c, dict) else c[4]


def calc_atr(candles: list, period: int = 14) -> float:
    """RU: Расчёт среднего истинного диапазона (ATR). / EN: Average True Range (ATR) calculation."""
    if len(candles) < period + 1:
        return 0.0
    trs = []
    for i in range(1, len(candles)):
        h, l, pc = get_high(candles[i]), get_low(candles[i]), get_close(candles[i-1])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-period:]) / period


def calc_cci_series(candles: list, period: int = 14) -> List[Optional[float]]:
    """RU: Расчёт значений CCI для всей серии свечей. / EN: Compute CCI series across all candles."""
    n = len(candles)
    cci_arr = [None] * n
    if n < period:
        return cci_arr
    tps = [(get_high(c) + get_low(c) + get_close(c)) / 3.0 for c in candles]
    for i in range(period - 1, n):
        sub = tps[i - period + 1:i + 1]
        sma_tp = sum(sub) / period
        mad = sum(abs(tp - sma_tp) for tp in sub) / period
        if mad == 0:
            cci_arr[i] = 0.0
        else:
            cci_arr[i] = (tps[i] - sma_tp) / (0.015 * mad)
    return cci_arr


def calc_cci(candles: list, period: int = 14) -> Optional[float]:
    """RU: Расчёт текущего индекса товарного канала (CCI). / EN: Commodity Channel Index (CCI) calculation."""
    arr = calc_cci_series(candles, period)
    return arr[-1] if arr else None


# =====================================================================
# [Arena.ai Agent / Патч: Расчет индикатора силы тренда ADX]
# RU: Расчет индекса силы тренда ADX (Average Directional Index).
# EN: Trend strength index calculation (ADX series and scalar helper).
# =====================================================================
def calc_adx_series(candles: list, period: int = 14) -> List[Optional[float]]:
    """RU: Расчёт индикатора ADX (0..100) для серии свечей. / EN: Calculate ADX series."""
    n = len(candles)
    adx_arr = [None] * n
    if n < period * 2:
        return adx_arr

    trs = [0.0] * n
    plus_dms = [0.0] * n
    minus_dms = [0.0] * n

    for i in range(1, n):
        h, l = get_high(candles[i]), get_low(candles[i])
        ph, pl, pc = get_high(candles[i - 1]), get_low(candles[i - 1]), get_close(candles[i - 1])
        trs[i] = max(h - l, abs(h - pc), abs(l - pc))
        up = h - ph
        down = pl - l
        plus_dms[i] = up if up > down and up > 0 else 0.0
        minus_dms[i] = down if down > up and down > 0 else 0.0

    dx_arr = [None] * n
    for i in range(period, n):
        atr_sum = sum(trs[i - period + 1:i + 1])
        p_dm_sum = sum(plus_dms[i - period + 1:i + 1])
        m_dm_sum = sum(minus_dms[i - period + 1:i + 1])
        if atr_sum <= 0:
            dx_arr[i] = 0.0
            continue
        p_di = (p_dm_sum / atr_sum) * 100.0
        m_di = (m_dm_sum / atr_sum) * 100.0
        di_sum = p_di + m_di
        dx_arr[i] = (abs(p_di - m_di) / di_sum * 100.0) if di_sum > 0 else 0.0

    for i in range(period * 2 - 1, n):
        valid_dx = [dx_arr[k] for k in range(i - period + 1, i + 1) if dx_arr[k] is not None]
        if len(valid_dx) == period:
            adx_arr[i] = sum(valid_dx) / period

    return adx_arr


def calc_adx(candles: list, period: int = 14) -> Optional[float]:
    """RU: Расчёт последнего значения ADX. / EN: Compute latest ADX value."""
    arr = calc_adx_series(candles, period)
    return arr[-1] if arr and arr[-1] is not None else None


# =====================================================================
# [Arena.ai Agent / Патч: Детектор дивергенции цены и CCI]
# RU: Проверка бычьей / медвежьей дивергенции: цена делает новый экстремум, а CCI — нет.
# EN: Price-to-CCI divergence verification (price makes new extreme while CCI fails).
# =====================================================================
def check_divergence(
    candles: list,
    cci_arr: list,
    idx: int,
    signal: str,
    lookback: int = 15,
    min_dist: int = 2
) -> Tuple[bool, str]:
    """
    RU: Проверка дивергенции между ценой и осциллятором CCI.
        - CALL: Цена делает новый или равный минимум (low <= prev_low), а CCI формирует
                более высокий минимум (cci > prev_cci), сигнализируя об иссякании давления продаж.
        - PUT:  Цена делает новый или равный максимум (high >= prev_high), а CCI формирует
                более низкий максимум (cci < prev_cci), сигнализируя об иссякании давления покупок.
    EN: Detect price-to-CCI momentum divergence.
        - CALL: Price reaches lower/equal low, while CCI forms higher low.
        - PUT:  Price reaches higher/equal high, while CCI forms lower high.
    """
    if idx < min_dist + 2:
        return False, "мало истории"

    curr_cci = cci_arr[idx]
    if curr_cci is None:
        return False, "нет CCI"

    start_idx = max(0, idx - lookback)
    end_idx = idx - min_dist

    if signal == "CALL":
        curr_low = min(get_low(candles[k]) for k in range(max(0, idx - 1), idx + 1))
        # 1. Поиск локального минимума (пивота) в окне lookback
        for k in range(start_idx + 1, end_idx):
            is_pivot = get_low(candles[k]) <= get_low(candles[k - 1]) and get_low(candles[k]) <= get_low(candles[k + 1])
            prev_cci_val = cci_arr[k]
            if is_pivot and prev_cci_val is not None:
                prev_low = get_low(candles[k])
                # Цена обновила/повторила минимум, а CCI выше (бычья дивергенция)
                if curr_low <= prev_low * 1.0005 and curr_cci > prev_cci_val:
                    return True, f"Бычья дивергенция (low {curr_low:.5f} <= {prev_low:.5f}, CCI {curr_cci:.1f} > {prev_cci_val:.1f})"

        # 2. Проверка по абсолютному минимуму окна lookback
        k_min = min(range(start_idx, end_idx), key=lambda k: get_low(candles[k]))
        prev_low = get_low(candles[k_min])
        prev_cci_val = cci_arr[k_min]
        if prev_cci_val is not None and curr_low <= prev_low * 1.0005 and curr_cci > prev_cci_val:
            return True, f"Бычья дивергенция (low {curr_low:.5f} <= {prev_low:.5f}, CCI {curr_cci:.1f} > {prev_cci_val:.1f})"

        return False, "нет бычьей дивергенции"

    elif signal == "PUT":
        curr_high = max(get_high(candles[k]) for k in range(max(0, idx - 1), idx + 1))
        # 1. Поиск локального максимума (пивота) в окне lookback
        for k in range(start_idx + 1, end_idx):
            is_pivot = get_high(candles[k]) >= get_high(candles[k - 1]) and get_high(candles[k]) >= get_high(candles[k + 1])
            prev_cci_val = cci_arr[k]
            if is_pivot and prev_cci_val is not None:
                prev_high = get_high(candles[k])
                # Цена обновила/повторила максимум, а CCI ниже (медвежья дивергенция)
                if curr_high >= prev_high * 0.9995 and curr_cci < prev_cci_val:
                    return True, f"Медвежья дивергенция (high {curr_high:.5f} >= {prev_high:.5f}, CCI {curr_cci:.1f} < {prev_cci_val:.1f})"

        # 2. Проверка по абсолютному максимуму окна lookback
        k_max = max(range(start_idx, end_idx), key=lambda k: get_high(candles[k]))
        prev_high = get_high(candles[k_max])
        prev_cci_val = cci_arr[k_max]
        if prev_cci_val is not None and curr_high >= prev_high * 0.9995 and curr_cci < prev_cci_val:
            return True, f"Медвежья дивергенция (high {curr_high:.5f} >= {prev_high:.5f}, CCI {curr_cci:.1f} < {prev_cci_val:.1f})"

        return False, "нет медвежьей дивергенции"

    return False, "неизвестный сигнал"


# =====================================================================
# [DeepSeek / Исходный код: PATCH_041]
# RU: Построение зон поддержки и сопротивления на основе пивотов и ATR.
# EN: Construct S/R zones from left/right pivot highs and lows merged by ATR.
# =====================================================================
def find_zones(candles: list, left: int = 4, right: int = 2, atr_mult: float = 0.30, merge_mult: float = 0.50) -> list:
    """RU: Строит зоны S/R по пивотам, сливает близкие. / EN: Build S/R zones via pivots and merge close levels."""
    atr_val = calc_atr(candles, 14)
    if atr_val == 0:
        return []

    half_zone = atr_val * atr_mult / 2
    merge_dist = atr_val * merge_mult

    zones = []
    for i in range(left, len(candles) - right - 1):
        is_res = True
        for k in range(1, left + 1):
            if get_high(candles[i-k]) >= get_high(candles[i]):
                is_res = False
                break
        for k in range(1, right + 1):
            if get_high(candles[i+k]) > get_high(candles[i]):
                is_res = False
                break

        if is_res:
            mid = get_high(candles[i])
            zones.append({"side": "resistance", "mid": mid, "top": mid + half_zone, "bot": mid - half_zone, "born": i})

        is_sup = True
        for k in range(1, left + 1):
            if get_low(candles[i-k]) <= get_low(candles[i]):
                is_sup = False
                break
        for k in range(1, right + 1):
            if get_low(candles[i+k]) < get_low(candles[i]):
                is_sup = False
                break

        if is_sup:
            mid = get_low(candles[i])
            zones.append({"side": "support", "mid": mid, "top": mid + half_zone, "bot": mid - half_zone, "born": i})

    merged = []
    for z in zones:
        merged_flag = False
        for m in merged:
            if m["side"] == z["side"] and abs(m["mid"] - z["mid"]) <= merge_dist:
                m["mid"] = (m["mid"] + z["mid"]) / 2
                m["top"] = m["mid"] + half_zone
                m["bot"] = m["mid"] - half_zone
                merged_flag = True
                break
        if not merged_flag:
            merged.append(z)
    return merged


# =====================================================================
# [DeepSeek / Исходный код: PATCH_041 / PATCH_047 / PATCH_058]
# + [Arena.ai Agent / Патч: Фильтр ADX и дивергенция]
# RU: Полный анализ пары по логике SR_CCI (касание зоны + экстремум CCI + 5м тренд + ADX <= 25 + Дивергенция).
# EN: Full SR_CCI analysis (zone touch in 3 candles + CCI extreme + 5m trend + ADX <= 25 + Divergence).
# =====================================================================
async def full_analysis_sr_cci(client, pair: str, cfg: dict, fetch_candles, get_current_price, force_refresh: bool = False) -> Tuple[Optional[str], Optional[float], str]:
    c1 = await fetch_candles(client, pair, 60, 100, force_refresh=force_refresh)
    if not c1 or len(c1) < 50:
        return None, None, "NO_DATA"

    price = await get_current_price(client, pair)
    if price is None:
        price = get_close(c1[-1])

    cci_arr = calc_cci_series(c1, 14)
    cci_val = cci_arr[-1]
    if cci_val is None:
        return None, None, "NO_CCI"

    left = cfg.get("sr_cci_left", 4)
    right = cfg.get("sr_cci_right", 2)
    zones = find_zones(c1, left=left, right=right)
    if not zones:
        logger.info(f"   [SR_CCI] {pair}: NO_ZONES (свечей: {len(c1)}, CCI: {cci_val:.1f})")
        return None, None, "NO_ZONES"

    signal = None
    lookback = 3
    recent = c1[-lookback:]
    touched_support = False
    touched_resistance = False

    for c in recent:
        c_low = get_low(c)
        c_high = get_high(c)
        for z in zones:
            if z["side"] == "support" and c_low <= z["top"] and c_high >= z["bot"]:
                touched_support = True
            if z["side"] == "resistance" and c_high >= z["bot"] and c_low <= z["top"]:
                touched_resistance = True

    cci_oversold = cfg.get("cci_oversold", -100)
    cci_overbought = cfg.get("cci_overbought", 100)

    # 1. Первичный триггер отскока от зоны S/R
    if touched_support and cci_val < cci_oversold:
        signal = "CALL"
    elif touched_resistance and cci_val > cci_overbought:
        signal = "PUT"

    if not signal:
        logger.info(f"   [SR_CCI] {pair}: NO_SIGNAL (зон: {len(zones)}, CCI: {cci_val:.1f}, sup: {touched_support}, res: {touched_resistance})")
        return None, None, "NO_SIGNAL"

    # 2. Фильтр старшего 5м тренда (если включен)
    if cfg.get("sr_cci_trend_filter_enabled", False):
        try:
            _tf = cfg.get("sr_cci_trend_tf", 300)
            _c5 = await fetch_candles(client, pair, _tf, 100)
            if _c5 and len(_c5) >= 50:
                _closes5 = [get_close(c) for c in _c5]
                _e20 = sum(_closes5[-20:]) / 20
                _e50 = sum(_closes5[-50:]) / 50
                _trend_up = _e20 > _e50
                if signal == "CALL" and not _trend_up:
                    logger.info(f"   [SR_CCI] Поддержка + CCI {cci_val:.1f}, но тренд 5м DOWN — пропуск CALL")
                    return None, None, "TREND_5M_CONFLICT"
                elif signal == "PUT" and _trend_up:
                    logger.info(f"   [SR_CCI] Сопротивление + CCI {cci_val:.1f}, но тренд 5м UP — пропуск PUT")
                    return None, None, "TREND_5M_CONFLICT"
        except Exception as e:
            logger.debug(f"PATCH_058: ошибка тренд-фильтра: {e}")

    # 3. Фильтр силы тренда ADX (не входить при ADX > 25, так как это сильный тренд)
    if cfg.get("sr_cci_adx_filter_enabled", True):
        adx_max = float(cfg.get("sr_cci_adx_max", 25.0))
        adx_val = calc_adx(c1, 14)
        if adx_val is not None and adx_val > adx_max:
            logger.info(
                f"   [SR_CCI] ADX {adx_val:.1f} > {adx_max:.1f} (сильный тренд) — отскок {signal} отменен"
            )
            return None, None, "ADX_TREND"

    # 4. Проверка дивергенции CCI (цена делает новый экстремум, а CCI — нет)
    if cfg.get("sr_cci_divergence_filter_enabled", True):
        div_lookback = int(cfg.get("sr_cci_divergence_lookback", 15))
        has_div, div_desc = check_divergence(c1, cci_arr, len(c1) - 1, signal, lookback=div_lookback)
        if not has_div:
            logger.info(
                f"   [SR_CCI] Нет подтверждения дивергенцией ({div_desc}) — пропуск {signal}"
            )
            return None, None, "NO_DIVERGENCE"
        else:
            logger.info(f"   [SR_CCI] ⚡ Подтверждена {div_desc}")

    if signal == "CALL":
        logger.info(f"   [SR_CCI] ✅ Поддержка + CCI {cci_val:.1f} + ADX OK + Дивергенция -> CALL")
    else:
        logger.info(f"   [SR_CCI] ✅ Сопротивление + CCI {cci_val:.1f} + ADX OK + Дивергенция -> PUT")

    return signal, price, "OK"


# =====================================================================
# [DeepSeek / Исходный код: PATCH_051]
# + [Arena.ai Agent / Патч: O(N) бэктест с ADX и дивергенцией]
# RU: Высокоскоростной O(N) алгоритм бэктеста для пакетного пересчета винрейта.
# EN: High-performance O(N) backtesting routine for batch pair winrate analysis.
# =====================================================================
def backtest_sr_cci(candles: list, cfg: dict) -> tuple:
    """
    RU: Быстрый бэктест стратегии SR_CCI с фильтрацией ADX и дивергенции.
    EN: Fast O(N) backtest routine for SR_CCI strategy with ADX and divergence checks.
    """
    wins = 0
    losses = 0
    expiry = 1
    n = len(candles)
    if n < 100:
        return 0, 0

    left = cfg.get("sr_cci_left", 4)
    right = cfg.get("sr_cci_right", 2)
    atr_period = 14
    cci_period = 14
    atr_mult = 0.30
    merge_mult = 0.50
    cci_oversold = cfg.get("cci_oversold", -100)
    cci_overbought = cfg.get("cci_overbought", 100)
    lookback = 3

    adx_filter = cfg.get("sr_cci_adx_filter_enabled", True)
    adx_max = float(cfg.get("sr_cci_adx_max", 25.0))
    div_filter = cfg.get("sr_cci_divergence_filter_enabled", True)
    div_lookback = int(cfg.get("sr_cci_divergence_lookback", 15))

    # Предварительный расчет ATR
    trs = [0.0] * n
    for i in range(1, n):
        h = get_high(candles[i])
        l = get_low(candles[i])
        pc = get_close(candles[i-1])
        trs[i] = max(h - l, abs(h - pc), abs(l - pc))
    atr_arr = [0.0] * n
    for i in range(atr_period - 1, n):
        s = 0.0
        for k in range(i - atr_period + 1, i + 1):
            s += trs[k]
        atr_arr[i] = s / atr_period

    # Предварительный расчет рядов CCI и ADX
    cci_arr = calc_cci_series(candles, cci_period)
    adx_arr = calc_adx_series(candles, 14) if adx_filter else [None] * n

    # Построение пивотов и зон поддержки/сопротивления
    raw_pivots = []
    for i in range(left, n - right - 1):
        is_res = True
        for k in range(1, left + 1):
            if get_high(candles[i-k]) >= get_high(candles[i]):
                is_res = False
                break
        if is_res:
            for k in range(1, right + 1):
                if get_high(candles[i+k]) > get_high(candles[i]):
                    is_res = False
                    break
        if is_res:
            a = atr_arr[i] if atr_arr[i] > 0 else 0.0001
            half = a * atr_mult / 2
            mid = get_high(candles[i])
            raw_pivots.append((i + right, "resistance", mid + half, mid - half, mid, a))

        is_sup = True
        for k in range(1, left + 1):
            if get_low(candles[i-k]) <= get_low(candles[i]):
                is_sup = False
                break
        if is_sup:
            for k in range(1, right + 1):
                if get_low(candles[i+k]) < get_low(candles[i]):
                    is_sup = False
                    break
        if is_sup:
            a = atr_arr[i] if atr_arr[i] > 0 else 0.0001
            half = a * atr_mult / 2
            mid = get_low(candles[i])
            raw_pivots.append((i + right, "support", mid + half, mid - half, mid, a))

    zones = []
    for (born, side, top, bot, mid, a) in raw_pivots:
        merged = False
        for idx, z in enumerate(zones):
            if z[1] == side and abs(z[4] - mid) <= a * merge_mult:
                new_mid = (z[4] + mid) / 2
                new_half = (z[2] - z[3] + top - bot) / 4
                zones[idx] = [max(z[0], born), side, new_mid + new_half, new_mid - new_half, new_mid, a]
                merged = True
                break
        if not merged:
            zones.append([born, side, top, bot, mid, a])

    # Основной цикл симуляции сделок
    for i in range(50, n - expiry - 1):
        cci_val = cci_arr[i]
        if cci_val is None:
            continue

        recent_start = max(0, i - lookback + 1)
        active = [z for z in zones if z[0] <= i]
        if not active:
            continue

        touched_support = False
        touched_resistance = False
        for k in range(recent_start, i + 1):
            c_low = get_low(candles[k])
            c_high = get_high(candles[k])
            for z in active:
                if c_high < z[3] or c_low > z[2]:
                    continue
                if z[1] == "support":
                    touched_support = True
                else:
                    touched_resistance = True
            if touched_support and touched_resistance:
                break

        signal = None
        if touched_support and cci_val < cci_oversold:
            signal = "CALL"
        elif touched_resistance and cci_val > cci_overbought:
            signal = "PUT"

        if signal:
            # 1. Фильтр ADX (не входить при сильном тренде)
            if adx_filter:
                adx_val = adx_arr[i]
                if adx_val is not None and adx_val > adx_max:
                    continue

            # 2. Фильтр дивергенции CCI
            if div_filter:
                div_ok, _ = check_divergence(candles, cci_arr, i, signal, lookback=div_lookback)
                if not div_ok:
                    continue

            entry_price = get_close(candles[i])
            exit_price = get_close(candles[i + expiry])
            if signal == "CALL":
                if exit_price > entry_price:
                    wins += 1
                else:
                    losses += 1
            else:
                if exit_price < entry_price:
                    wins += 1
                else:
                    losses += 1

    return wins, losses
