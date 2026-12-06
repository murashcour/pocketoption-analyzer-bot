# -*- coding: utf-8 -*-
"""
strategy_orchestrator.py: Диспетчер стратегий (SR_CCI, Classic, FlipCore).
Central strategy dispatcher delegating analysis to SR_CCI, Classic, or FlipCore engines.

[Arena.ai Agent / Рефакторинг]:
  - RU: Выделение функции full_analysis() в единый диспетчер стратегий;
        устранение циклических зависимостей между движком исполнения и стратегиями.
  - EN: Modular extraction of full_analysis() into a unified strategy router;
        resolved circular dependency between execution engine and individual strategies.
[DeepSeek / Исходный код]:
  - RU: Мульти-ТФ логика Classic-стратегии (фильтры CCI, ADX, Squeeze, VWAP, 5m тренд EMA).
  - EN: Multi-timeframe Classic pipeline (CCI, ADX, Squeeze, VWAP, and 5m EMA trend filter).
"""
from typing import Optional, Tuple

from candles import get_close
from config_manager import CFG, logger
from indicators import adx, calc_squeeze, calc_vwap, cci, ema
from market_data import fetch_candles, get_current_price
from strategy_classic import (
    analyze_1m,
    check_sr_proximity,
    check_volatility,
    find_support_resistance,
    calc_adx,
    calc_cci_series,
    check_divergence,
)
from strategy_sr_cci import full_analysis_sr_cci

# =====================================================================
# [DeepSeek / Исходный код: PATCH_097e]
# RU: Проверка доступности модуля Flip Core (UT Bot ATR Trailing Stop).
# EN: Check availability of Flip Core strategy module.
# =====================================================================
try:
    from strategy_flip_core import full_analysis_flip_core
    FLIP_CORE_AVAILABLE = True
except ImportError:
    FLIP_CORE_AVAILABLE = False
    full_analysis_flip_core = None


# =====================================================================
# [Arena.ai Agent / Диспетчер стратегий] + [DeepSeek / Мульти-ТФ анализ]
# RU: Главная функция полного анализа рынка; делегирует выбранной стратегии.
# EN: Master full_analysis entrypoint routing to active configured strategy.
# =====================================================================
async def full_analysis(client, pair: str, force_refresh: bool = False) -> Tuple[Optional[str], Optional[float], str]:
    """
    RU: Мульти-ТФ анализ: 1м + 5м + S/R + ATR + фильтры. Возвращает (сигнал, цена, причина).
    EN: Multi-TF analysis: 1m + 5m + S/R + ATR + filters. Returns (signal, price, reason).
    """
    strat_mode = CFG.get("strategy_mode", "FlipCore")
    logger.info(f"   [Стратегия: {strat_mode}] Анализ {pair}...")

    # [DeepSeek / Исходный код: PATCH_097e]
    # RU: Маршрутизация на FlipCore при выборе стратегии
    # EN: Route to FlipCore engine when configured
    if strat_mode == "FlipCore":
        if FLIP_CORE_AVAILABLE:
            return await full_analysis_flip_core(client, pair, CFG, fetch_candles, get_current_price, force_refresh=force_refresh)
        else:
            logger.error("   ❌ Модуль strategy_flip_core недоступен! Проверьте импорт.")
            return None, None, "FLIP_CORE_UNAVAILABLE"

    # [DeepSeek / Исходный код: PATCH_041]
    # RU: Маршрутизация на SR_CCI (BinoView clone)
    # EN: Route to SR_CCI engine (BinoView clone)
    if strat_mode == "SR_CCI":
        return await full_analysis_sr_cci(client, pair, CFG, fetch_candles, get_current_price, force_refresh=force_refresh)

    # =================================================================
    # [DeepSeek / Исходный код: Classic-стратегия]
    # RU: Быстрый первичный скрининг 1-минутных свечей
    # EN: Fast initial screening of 1-minute candle series
    # =================================================================
    c1 = await fetch_candles(client, pair, 60, 100, force_refresh=force_refresh)
    if not c1 or len(c1) < 50:
        logger.info(f"   [{pair}] Мало данных 1м")
        return None, None, "NO_DATA"

    sig_1m = analyze_1m(c1)
    if sig_1m is None:
        return None, None, "NO_SIGNAL"

    # =================================================================
    # [DeepSeek / Исходный код: Мульти-ТФ подтверждение]
    # RU: Загрузка старших ТФ (5м, 15м) и проверка дополнительных фильтров
    # EN: Fetch higher timeframes (5m, 15m) and verify multi-TF filters
    # =================================================================
    c5 = await fetch_candles(client, pair, 300, 100)
    c15 = await fetch_candles(client, pair, 900, 50)

    price = await get_current_price(client, pair)
    if price is None:
        price = get_close(c1[-1])

    # RU: Фильтр волатильности ATR / EN: ATR volatility filter
    ok_vol, msg_vol = check_volatility(c1, price)
    logger.info(f"   [Волатильность] {msg_vol}")
    if not ok_vol:
        return None, None, "ATR"

    # RU: Проверка близости уровней S/R / EN: Support/Resistance proximity check
    support, resistance = find_support_resistance(c1)
    ok_sr, msg_sr = check_sr_proximity(price, support, resistance, sig_1m)
    logger.info(f"   [S/R] {msg_sr}")
    if not ok_sr:
        logger.info(f"   [{pair}] S/R блокирует сделку")
        return None, None, "SR"

    # RU: Опциональный фильтр CCI / EN: Optional CCI momentum filter
    if CFG.get("cci_filter_enabled", False):
        cci_val = cci(c1, CFG.get("cci_period", 20))
        if cci_val is not None:
            logger.info(f"   [CCI] {cci_val:.1f}")
            if CFG.get("cci_block_opposite", True):
                if sig_1m == "CALL" and cci_val > CFG.get("cci_overbought", 100):
                    logger.info(f"   [CCI] перекуп ({cci_val:.1f}) — блок CALL")
                    return None, None, "CCI"
                if sig_1m == "PUT" and cci_val < CFG.get("cci_oversold", -100):
                    logger.info(f"   [CCI] перепродан ({cci_val:.1f}) — блок PUT")
                    return None, None, "CCI"

    # RU: Фильтр силы тренда ADX / EN: ADX trend strength filter
    if CFG.get("adx_filter_enabled", False):
        adx_val = adx(c1, 14)
        if adx_val is not None:
            logger.info(f"   [ADX] {adx_val:.1f} (порог {CFG.get('adx_min', 20.0)})")
            if adx_val < CFG.get("adx_min", 20.0):
                logger.info(f"   [ADX] флэт (< {CFG.get('adx_min', 20.0)}) — пропуск")
                return None, None, "ADX_FLAT"

    # RU: Фильтр сжатия волатильности Squeeze / EN: Squeeze volatility compression filter
    if CFG.get("squeeze_filter_enabled", False):
        is_squeeze = calc_squeeze(c1)
        if is_squeeze:
            logger.info("   [Squeeze] сжатие BB внутри KC — пропуск")
            return None, None, "SQUEEZE"

    # RU: Фильтр VWAP / EN: VWAP baseline price position filter
    if CFG.get("vwap_filter_enabled", False):
        vwap_val = calc_vwap(c1)
        if vwap_val is not None:
            logger.info(f"   [VWAP] {vwap_val:.5f} | цена {price:.5f}")
            if price > vwap_val and sig_1m == "PUT":
                logger.info("   [VWAP] цена выше VWAP — блокирую PUT")
                return None, None, "VWAP_CONFLICT"
            if price < vwap_val and sig_1m == "CALL":
                logger.info("   [VWAP] цена ниже VWAP — блокирую CALL")
                return None, None, "VWAP_CONFLICT"

    # RU: Фильтр направления 5м тренда (EMA20 vs EMA50) / EN: 5m trend confirmation (EMA20 vs EMA50)
    if c5 and len(c5) >= 30:
        closes_5 = [get_close(c) for c in c5]
        e20_5 = ema(closes_5, 20)
        e50_5 = ema(closes_5, 50)
        if e20_5 is not None and e50_5 is not None:
            trend_5 = "CALL" if e20_5 > e50_5 else "PUT"
            logger.info(f"   [5м тренд] {trend_5} (EMA20 vs EMA50)")
            if trend_5 != sig_1m:
                logger.info(f"   [5м тренд] конфликт с 1м ({sig_1m}) — WEAK_SIGNAL (продолжаем)")
    else:
        logger.info(f"   [{pair}] 5м мало данных (тренд не проверен)")

    # =================================================================
    # [Arena.ai Agent / Защитные фильтры Classic: ADX и Дивергенция]
    # =================================================================
    # 1. Фильтр тренда ADX (подавление входа против сильного тренда)
    if CFG.get("classic_adx_filter_enabled", True):
        adx_max = float(CFG.get("classic_adx_max", 25.0))
        adx_val = calc_adx(c1, 14)
        if adx_val is not None and adx_val > adx_max:
            logger.info(
                f"   [Classic] ADX {adx_val:.1f} > {adx_max:.1f} (сильный тренд) — отмена {sig_1m} [ADX_TREND]"
            )
            return None, None, "ADX_TREND"

    # 2. Фильтр дивергенции CCI
    if CFG.get("classic_divergence_filter_enabled", True):
        div_lookback = int(CFG.get("classic_divergence_lookback", 15))
        cci_arr = calc_cci_series(c1, 14)
        has_div, div_desc = check_divergence(c1, cci_arr, len(c1) - 1, sig_1m, lookback=div_lookback)
        if not has_div:
            logger.info(
                f"   [Classic] Нет подтверждения дивергенцией ({div_desc}) — отмена {sig_1m} [NO_DIVERGENCE]"
            )
            return None, None, "NO_DIVERGENCE"
        logger.info(f"   [Classic] ⚡ Подтверждена {div_desc}")
    # =================================================================

    if sig_1m == "CALL":
        print(f"\033[94m   🎯 СИГНАЛ: {sig_1m} (1м + 5м + 15м + S/R + ATR OK) @ {price}\033[0m")
    else:
        print(f"\033[91m   🎯 СИГНАЛ: {sig_1m} (1м + 5м + 15м + S/R + ATR OK) @ {price}\033[0m")
    logger.info(f"   🎯 СИГНАЛ: {sig_1m} (1м + 5м + 15м + S/R + ATR OK) @ {price}")
    return sig_1m, price, "OK"
