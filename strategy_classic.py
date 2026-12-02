# -*- coding: utf-8 -*-
"""
strategy_classic.py: Классическая мульти-индикаторная стратегия (SMA, EMA, RSI, ATR, S/R).
Classic multi-indicator technical analysis strategy combining SMA, EMA, RSI, ATR, and S/R levels.

[Arena.ai Agent / Рефакторинг]:
  - RU: Выделение классической стратегии в отдельный специализированный модуль.
  - EN: Modular extraction of classic multi-indicator strategy routines into standalone module.
[DeepSeek / Исходный код]:
  - RU: Логика подтверждений 1м свечи (EMA20/50, SMA14, RSI14), поиск уровней S/R, ATR-фильтр.
  - EN: 1m confirmation voting logic (EMA20/50, SMA14, RSI14), S/R proximity checks, ATR volatility.
"""
from typing import List, Optional, Tuple

from candles import get_close, get_high, get_low, get_open
from config_manager import CFG, logger
from indicators import atr, rsi, sma, ema


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Анализ 1-минутного ТФ на основе голосов индикаторов (SMA, EMA, RSI).
# EN: 1-minute candle indicator analysis and confirmation voting system.
# =====================================================================
def analyze_1m(candles: List) -> Optional[str]:
    """RU: Полный анализ 1м свечей (CALL/PUT/None). / EN: 1m candle evaluation (returns CALL/PUT/None)."""
    if len(candles) < 50:
        return None

    closes = [get_close(c) for c in candles]
    price = closes[-1]

    s14 = sma(closes, 14)
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    r14 = rsi(closes, 14)

    if any(x is None for x in [s14, e20, e50, r14]):
        return None

    if r14 < CFG.get("rsi_oversold", 25) or r14 > CFG.get("rsi_overbought", 75):
        return None
    if CFG.get("rsi_bear_max", 47) <= r14 <= CFG.get("rsi_bull_min", 53):
        return None

    bull = bear = 0
    if r14 > CFG.get("rsi_bull_min", 53):
        bull += 1
    elif r14 < CFG.get("rsi_bear_max", 47):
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
    mc = CFG.get("min_confirmations", 3)

    if bull >= mc and bull > bear and bull < total:
        logger.info(f"   [1м] CALL | {bull}/{total}")
        return "CALL"
    if bear >= mc and bear > bull and bear < total:
        logger.info(f"   [1м] PUT | {bear}/{total}")
        return "PUT"
    if bull == total and bull >= mc:
        if r14 is not None and (r14 > CFG.get("rsi_overbought", 75) or r14 < CFG.get("rsi_oversold", 25)):
            logger.info(f"   [1м] CALL | {bull}/{total} (все!) — RSI в крайней зоне ({r14:.1f}), пропуск")
            return None
        logger.info(f"   [1м] CALL | {bull}/{total} (все!)")
        return "CALL"
    if bear == total and bear >= mc:
        if r14 is not None and (r14 > CFG.get("rsi_overbought", 75) or r14 < CFG.get("rsi_oversold", 25)):
            logger.info(f"   [1м] PUT | {bear}/{total} (все!) — RSI в крайней зоне ({r14:.1f}), пропуск")
            return None
        logger.info(f"   [1м] PUT | {bear}/{total} (все!)")
        return "PUT"

    logger.info(f"   [1м] Нет ({bull}/{bear})")
    return None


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
# [DeepSeek / Исходный код: Бэктест Classic-стратегии по свечам]
# RU: Симуляция сделок по логике Classic для сбора pair_stats.
# EN: Classic strategy backtest simulation over candles for pair_stats.
# =====================================================================
def backtest_classic(candles: list, cfg: dict = None) -> Tuple[int, int]:
    """RU: Бэктест Classic на свечах (wins, losses). / EN: Classic backtest returning (wins, losses)."""
    if len(candles) < 51:
        return 0, 0
    from candles import get_close
    wins = losses = 0
    window_size = 100
    for i in range(50, len(candles) - 1):
        start = max(0, i - window_size + 1)
        window = candles[start:i + 1]
        if len(window) < 50:
            continue
        sig = analyze_1m(window)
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
        next_close = get_close(candles[i + 1])
        if (sig == "CALL" and next_close > price) or (sig == "PUT" and next_close < price):
            wins += 1
        else:
            losses += 1
    return wins, losses
