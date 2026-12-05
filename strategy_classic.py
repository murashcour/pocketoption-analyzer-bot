# -*- coding: utf-8 -*-
"""
strategy_classic.py: Классическая мульти-индикаторная стратегия (SMA, EMA, RSI, ATR, S/R)
с защитным фильтром тренда ADX и проверкой дивергенции CCI.

Classic multi-indicator technical analysis strategy combining SMA, EMA, RSI, ATR, and S/R levels
enhanced with ADX trend suppression and price-to-CCI momentum divergence validation.

[Arena.ai Agent / Патч: Защитные фильтры ADX и дивергенции CCI]:
  - RU: 1. Добавлен расчет ADX (calc_adx_series, calc_adx) и подавление ложных отскоков против тренда (ADX > 25.0);
        2. Добавлен расчет CCI (calc_cci_series, calc_cci) и детектор бычьей/медвежьей дивергенции check_divergence;
        3. Защита на шагах мартингейла от затяжных однонаправленных трендов (EURCHF, EURGBP);
        4. Синхронизированы функции анализа live-рынка (analyze_1m, full_analysis_classic) и бэктестера backtest_classic.
  - EN: 1. Added ADX series & scalar calculation with runaway trend suppression (ADX > 25.0);
        2. Added CCI series calculation and bullish/bearish divergence detector;
        3. Martingale safety against relentless directional trend moves;
        4. Synchronized live execution functions and historical 48h candle backtester.
[DeepSeek / Исходный код]:
  - RU: Логика подтверждений 1м свечи (EMA20/50, SMA14, RSI14), поиск уровней S/R, ATR-фильтр.
  - EN: 1m confirmation voting logic (EMA20/50, SMA14, RSI14), S/R proximity checks, ATR volatility.
"""
from typing import List, Optional, Tuple

from candles import get_close, get_high, get_low, get_open
from config_manager import CFG, logger
from indicators import atr, rsi, sma, ema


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
# [Arena.ai Agent / Патч: Расчет индикатора CCI]
# RU: Расчет Commodity Channel Index для серии и последней свечи.
# EN: Commodity Channel Index calculation (series and scalar).
# =====================================================================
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
# [DeepSeek / Исходный код] + [Arena.ai Agent / Защитные фильтры]
# RU: Анализ 1-минутного ТФ на основе голосов индикаторов (SMA, EMA, RSI)
#     с опциональной проверкой защитных фильтров ADX и Дивергенции.
# EN: 1-minute candle indicator analysis and confirmation voting system
#     with optional ADX and CCI divergence filters.
# =====================================================================
def analyze_1m(candles: List, check_filters: bool = True, cfg: Optional[dict] = None) -> Optional[str]:
    """
    RU: Полный анализ 1м свечей (CALL/PUT/None).
        При check_filters=True применяются фильтры ADX тренда и дивергенции CCI.
    EN: 1m candle evaluation (returns CALL/PUT/None).
        Applies ADX trend suppression and CCI divergence validation if check_filters=True.
    """
    if len(candles) < 50:
        return None

    active_cfg = cfg or CFG
    closes = [get_close(c) for c in candles]
    price = closes[-1]

    s14 = sma(closes, 14)
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    r14 = rsi(closes, 14)

    if any(x is None for x in [s14, e20, e50, r14]):
        return None

    if r14 < active_cfg.get("rsi_oversold", 25) or r14 > active_cfg.get("rsi_overbought", 75):
        return None
    if active_cfg.get("rsi_bear_max", 47) <= r14 <= active_cfg.get("rsi_bull_min", 53):
        return None

    bull = bear = 0
    if r14 > active_cfg.get("rsi_bull_min", 53):
        bull += 1
    elif r14 < active_cfg.get("rsi_bear_max", 47):
        bear += 1

    for level in [e20, e50, s14]:
        if price > level:
            bull += 1
        else:
            bear += 1

    if e20 > e50:
        bull += 1
    else:
        bear += 1

    total = bull + bear
    mc = active_cfg.get("min_confirmations", 3)
    signal = None

    if bull >= mc and bull > bear and bull < total:
        logger.info(f"   [1м] CALL | {bull}/{total}")
        signal = "CALL"
    elif bear >= mc and bear > bull and bear < total:
        logger.info(f"   [1м] PUT | {bear}/{total}")
        signal = "PUT"
    elif bull == total and bull >= mc:
        if r14 is not None and (r14 > active_cfg.get("rsi_overbought", 75) or r14 < active_cfg.get("rsi_oversold", 25)):
            logger.info(f"   [1м] CALL | {bull}/{total} (все!) — RSI в крайней зоне ({r14:.1f}), пропуск")
            return None
        logger.info(f"   [1м] CALL | {bull}/{total} (все!)")
        signal = "CALL"
    elif bear == total and bear >= mc:
        if r14 is not None and (r14 > active_cfg.get("rsi_overbought", 75) or r14 < active_cfg.get("rsi_oversold", 25)):
            logger.info(f"   [1м] PUT | {bear}/{total} (все!) — RSI в крайней зоне ({r14:.1f}), пропуск")
            return None
        logger.info(f"   [1м] PUT | {bear}/{total} (все!)")
        signal = "PUT"
    else:
        logger.info(f"   [1м] Нет ({bull}/{bear})")
        return None

    # [Arena.ai Agent / Проверка защитных фильтров ADX и Дивергенции]
    if check_filters and signal:
        # 1. Фильтр тренда ADX (подавление входа против сильного тренда)
        if active_cfg.get("classic_adx_filter_enabled", True):
            adx_max = float(active_cfg.get("classic_adx_max", 25.0))
            adx_val = calc_adx(candles, 14)
            if adx_val is not None and adx_val > adx_max:
                logger.info(
                    f"   [Classic] ADX {adx_val:.1f} > {adx_max:.1f} (сильный тренд) — отмена {signal} [ADX_TREND]"
                )
                return None

        # 2. Фильтр дивергенции CCI
        if active_cfg.get("classic_divergence_filter_enabled", True):
            div_lookback = int(active_cfg.get("classic_divergence_lookback", 15))
            cci_arr = calc_cci_series(candles, 14)
            has_div, div_desc = check_divergence(candles, cci_arr, len(candles) - 1, signal, lookback=div_lookback)
            if not has_div:
                logger.info(
                    f"   [Classic] Нет подтверждения дивергенцией ({div_desc}) — отмена {signal} [NO_DIVERGENCE]"
                )
                return None
            logger.info(f"   [Classic] ⚡ Подтверждена {div_desc}")

    return signal


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Поиск локальных уровней поддержки и сопротивления по min/max свечей.
# EN: Support and resistance level discovery based on recent highs/lows.
# =====================================================================
def find_support_resistance(candles: List) -> Tuple[float, float]:
    """RU: Поиск S/R за lookback свечей. / EN: Find S/R extremes within lookback window."""
    lookback = CFG.get("sr_lookback", 50)
    if lookback == 0:
        return 0.0, 0.0
    if len(candles) < lookback:
        lookback = len(candles)
    recent = candles[-lookback:]
    lows = [get_low(c) for c in recent]
    highs = [get_high(c) for c in recent]
    return min(lows), max(highs)


def check_sr_proximity(price: float, support: float, resistance: float,
                       signal: str) -> Tuple[bool, str]:
    """RU: Проверка близости цены к уровням S/R. / EN: Verify price proximity to S/R boundaries."""
    if support == 0.0 and resistance == 0.0:
        return True, "S/R отключён"
    if price <= 0:
        return True, "S/R: цена 0"
    threshold = price * CFG.get("sr_proximity_percent", 0.5) / 100

    if signal == "CALL":
        if abs(price - resistance) <= threshold:
            return False, f"Цена близко к сопротивлению {resistance:.5f}"
        if price > resistance:
            return False, f"Цена выше сопротивления {resistance:.5f}"
    else:  # PUT
        if abs(price - support) <= threshold:
            return False, f"Цена близко к поддержке {support:.5f}"
        if price < support:
            return False, f"Цена ниже поддержки {support:.5f}"

    return True, f"S/R OK (под {support:.5f}, сопр {resistance:.5f})"


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Фильтрация флэта по проценту ATR от текущей цены.
# EN: Flat market filter based on ATR percentage relative to current price.
# =====================================================================
def check_volatility(candles: List, price: float) -> Tuple[bool, str]:
    """RU: Проверка волатильности по ATR. / EN: Volatility check via ATR relative percentage."""
    atr_period = CFG.get("atr_period", 14)
    atr_min_pct = CFG.get("atr_min_percent", 0.015)
    atr_val = atr(candles, atr_period)
    if atr_val is None:
        return True, "ATR: мало данных"
    if price <= 0:
        return True, "ATR: цена 0"
    atr_percent = atr_val / price * 100
    if atr_percent < atr_min_pct:
        return False, f"ATR={atr_percent:.3f}% < {atr_min_pct}% (флэт)"
    return True, f"ATR={atr_percent:.3f}% OK"


# =====================================================================
# [DeepSeek / Исходный код: PATCH_039]
# RU: Адаптивный подбор времени экспирации сделки на основе ATR.
# EN: Adaptive expiration duration selection scaled by market ATR.
# =====================================================================
def get_adaptive_expiration(candles: List, price: float) -> int:
    default = CFG.get("expiration", 60)
    tf = int(CFG.get("flip_core_timeframe", CFG.get("timeframe", 60)))
    exp_min = int(CFG.get("adaptive_expiration_min", CFG.get("expiration_min", 30)))
    exp_max = int(CFG.get("adaptive_expiration_max", CFG.get("expiration_max", 120)))
    atr_val = atr(candles, CFG.get("atr_period", 14))
    if atr_val is None or price <= 0:
        return default
    atr_pct = atr_val / price * 100
    if tf <= 30:
        if atr_pct >= 0.04:
            exp = 30
        elif atr_pct >= 0.02:
            exp = 60
        else:
            exp = 90
    else:
        # RU: Для анализа на 1-минутных свечах (60с)
        if atr_pct >= 0.06:
            exp = 30
        elif atr_pct >= 0.035:
            exp = 60
        elif atr_pct >= 0.02:
            exp = 90
        else:
            exp = 120
    return max(exp_min, min(exp, exp_max))


# =====================================================================
# [Arena.ai Agent / Патч: Полный анализ Classic со всеми фильтрами]
# RU: Единая функция анализа Classic: EMA, RSI, S/R, ATR, ADX и Дивергенция.
# EN: Complete Classic analysis pipeline: EMA, RSI, S/R, ATR, ADX, and Divergence.
# =====================================================================
def full_analysis_classic(
    candles: List,
    price: Optional[float] = None,
    cfg: Optional[dict] = None
) -> Tuple[Optional[str], Optional[float], str]:
    """
    RU: Полный синхронный анализ Classic-стратегии. Возвращает (сигнал, цена, причина).
    EN: Full synchronous Classic strategy analysis returning (signal, price, reason).
    """
    active_cfg = cfg or CFG
    if not candles or len(candles) < 50:
        return None, None, "NO_DATA"

    # 1. Первичный скрининг сигналов по голосам EMA, SMA, RSI
    sig = analyze_1m(candles, check_filters=False, cfg=active_cfg)
    if sig is None:
        return None, None, "NO_SIGNAL"

    cur_price = price if price is not None else get_close(candles[-1])

    # 2. Фильтр волатильности ATR
    ok_vol, msg_vol = check_volatility(candles, cur_price)
    if not ok_vol:
        logger.info(f"   [Classic/Волатильность] {msg_vol}")
        return None, None, "ATR"

    # 3. Фильтр уровней S/R
    sup, res = find_support_resistance(candles)
    ok_sr, msg_sr = check_sr_proximity(cur_price, sup, res, sig)
    if not ok_sr:
        logger.info(f"   [Classic/S/R] {msg_sr}")
        return None, None, "SR"

    # 4. Фильтр силы тренда ADX (<= classic_adx_max, по умолчанию 25.0)
    if active_cfg.get("classic_adx_filter_enabled", True):
        adx_max = float(active_cfg.get("classic_adx_max", 25.0))
        adx_val = calc_adx(candles, 14)
        if adx_val is not None and adx_val > adx_max:
            logger.info(
                f"   [Classic] ADX {adx_val:.1f} > {adx_max:.1f} (сильный тренд) — отмена {sig} [ADX_TREND]"
            )
            return None, None, "ADX_TREND"

    # 5. Фильтр дивергенции цены и CCI
    if active_cfg.get("classic_divergence_filter_enabled", True):
        div_lookback = int(active_cfg.get("classic_divergence_lookback", 15))
        cci_arr = calc_cci_series(candles, 14)
        has_div, div_desc = check_divergence(candles, cci_arr, len(candles) - 1, sig, lookback=div_lookback)
        if not has_div:
            logger.info(
                f"   [Classic] Нет подтверждения дивергенцией ({div_desc}) — отмена {sig} [NO_DIVERGENCE]"
            )
            return None, None, "NO_DIVERGENCE"
        logger.info(f"   [Classic] ⚡ Подтверждена {div_desc}")

    return sig, cur_price, "OK"


# =====================================================================
# [DeepSeek / Исходный код: Бэктест Classic] + [Arena.ai Agent: O(N) ADX + Divergence]
# RU: Симуляция сделок по логике Classic с фильтрами ADX и Дивергенции для pair_stats.
# EN: Classic backtest simulation with vectorized ADX and Divergence filters.
# =====================================================================
def backtest_classic(candles: list, cfg: dict = None) -> Tuple[int, int]:
    """
    RU: Бэктест Classic на свечах (wins, losses) с учетом фильтров ADX и Дивергенции.
    EN: Classic backtest returning (wins, losses) honoring ADX and Divergence filters.
    """
    if len(candles) < 51:
        return 0, 0

    active_cfg = cfg or CFG
    adx_filter = active_cfg.get("classic_adx_filter_enabled", True)
    adx_max = float(active_cfg.get("classic_adx_max", 25.0))
    div_filter = active_cfg.get("classic_divergence_filter_enabled", True)
    div_lookback = int(active_cfg.get("classic_divergence_lookback", 15))

    n = len(candles)
    # Векторный предварительный расчет O(N) для быстрого бэктеста 48ч истории
    adx_arr = calc_adx_series(candles, 14) if adx_filter else [None] * n
    cci_arr = calc_cci_series(candles, 14) if div_filter else [None] * n

    wins = losses = 0
    window_size = 100

    for i in range(50, n - 1):
        start = max(0, i - window_size + 1)
        window = candles[start:i + 1]
        if len(window) < 50:
            continue

        # Базовый сигнал 1м свечи по индикаторам (без повторного медленного пересчета фильтров)
        sig = analyze_1m(window, check_filters=False, cfg=active_cfg)
        if sig is None:
            continue

        price = get_close(window[-1])
        ok_vol, _ = check_volatility(window, price)
        if not ok_vol:
            continue

        sup, res = find_support_resistance(window)
        ok_sr, _ = check_sr_proximity(price, sup, res, sig)
        if not ok_sr:
            continue

        # [Arena.ai Agent / Защитные фильтры]
        # 1. Фильтр тренда ADX (блокировка сделки при сильном направленном тренде)
        if adx_filter:
            adx_val = adx_arr[i]
            if adx_val is not None and adx_val > adx_max:
                continue

        # 2. Фильтр дивергенции CCI (цена обновила экстремум, а осциллятор подтверждает разворот)
        if div_filter:
            div_ok, _ = check_divergence(candles, cci_arr, i, sig, lookback=div_lookback)
            if not div_ok:
                continue

        next_close = get_close(candles[i + 1])
        if (sig == "CALL" and next_close > price) or (sig == "PUT" and next_close < price):
            wins += 1
        else:
            losses += 1

    return wins, losses
