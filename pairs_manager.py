# -*- coding: utf-8 -*-
"""
pairs_manager.py: Управление валютными парами, мониторинг payout и фильтрация блэклиста.
Currency pair management, payout range filtering, exotic blacklist enforcement, and backtest WR rotation.

[Arena.ai Agent / Рефакторинг]:
  - RU: Выделение менеджера пар в независимый модуль; интеграция с динамической ротацией.
  - EN: Modular extraction of asset pair manager; dynamic rotation support on zero signals.
[DeepSeek / Исходный код]:
  - RU: Черный список экзотики EXOTIC_BLACKLIST, парсер payout, бэктест-фильтр по CSV истории.
  - EN: EXOTIC_BLACKLIST, payout format parsing, CSV history backtester for winrate qualification.
"""
import csv
import json
import os
import time
from datetime import datetime
from typing import List, Optional, Tuple

from config_manager import BASE_DIR, CFG, logger
from strategy_sr_cci import backtest_sr_cci

try:
    from strategy_flip_core import backtest_flip_core
except ImportError:
    backtest_flip_core = None

try:
    from strategy_classic import backtest_classic
except ImportError:
    backtest_classic = None

# =====================================================================
# [DeepSeek / Исходный код]
# RU: Черный список низколиквидных и непредсказуемых OTC пар ("экзотика").
# EN: Exotic OTC blacklist containing unpredictable or illiquid assets.
# =====================================================================
EXOTIC_BLACKLIST = {
    "USDARS_otc", "SYPUSD_otc",
    "USDCLP_otc", "USDINR_otc", "USDPKR_otc", "USDBDT_otc",
    "USDEGP_otc", "NGNUSD_otc", "UAHUSD_otc", "USDPHP_otc",
    "USDMYR_otc", "JODCNY_otc", "OMRCNY_otc", "SARCNY_otc",
    "AEDCNY_otc", "QARCNY_otc", "EURRUB_otc", "LBPUSD_otc",
    "IRRUSD_otc", "YERUSD_otc", "MADUSD_otc", "USDDZD_otc",
    "BHDCNY_otc", "EURTRY_otc", "ZARUSD_otc", "USDIDR_otc",
    "USDTHB_otc", "USDCNH_otc"
}


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Получение допустимого диапазона доходности (payout) для пары (OTC vs Real).
# EN: Get allowed minimum and maximum payout boundaries for asset (OTC vs Real).
# =====================================================================
def get_payout_range(pair_name: str) -> Tuple[float, float]:
    """RU: Диапазон (min, max) payout для пары. / EN: Returns (min, max) payout for pair."""
    if pair_name.endswith("_otc"):
        return (
            CFG.get("payout_min_otc", 80),
            CFG.get("payout_max_otc", 92),
        )
    return (
        CFG.get("payout_min_real", 80),
        CFG.get("payout_max_real", 92),
    )


def parse_payout(raw) -> Optional[float]:
    """RU: Парсер сырого значения payout. / EN: Parse raw payout representation to float percentage."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        if 0 < v <= 1:
            v *= 100
        return v
    if isinstance(raw, str):
        s = raw.strip().replace("%", "")
        try:
            v = float(s)
            if 0 < v <= 1:
                v *= 100
            return v
        except ValueError:
            return None
    if isinstance(raw, dict):
        for key in ("payout", "value", "percent"):
            if key in raw:
                return parse_payout(raw[key])
    return None


async def check_payout(client, asset: str) -> Optional[float]:
    """RU: Запрос актуального payout через API. / EN: Request live payout percentage via broker API."""
    try:
        raw = await client.payout(asset)
        return parse_payout(raw)
    except Exception:
        return None


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Проверка доходности и ротация на другую пару, если payout вне диапазона.
# EN: Ensure pair payout satisfies config criteria or rotate to next available pair.
# =====================================================================
async def _ensure_good_payout(client, pair: str, step_name: str, state, stopper):
    """RU: Проверка payout с ротацией пар. / EN: Verify payout with automated pair rotation."""
    max_attempts = len(state.pairs) if state else 20
    attempts = 0
    changed = False

    while True:
        if stopper.requested():
            return pair, changed, False

        live_payout = await check_payout(client, pair)
        pmin, pmax = get_payout_range(pair)

        if live_payout is not None and pmin <= live_payout <= pmax:
            logger.info(f"   💹 {step_name}: payout {live_payout:.1f}% — OK на {pair}")
            return pair, changed, True

        logger.warning(
            f"   ⚠ {step_name}: payout {live_payout}% вне [{pmin}, {pmax}]% "
            f"на {pair} — меняю пару"
        )
        if state is not None:
            _old_pair = pair
            state.change_pair(f"{step_name}: payout вне диапазона")
            pair = state.current_pair()
            if pair == _old_pair:
                logger.warning(f"   ⚠ {step_name}: пара не сменилась ({pair}) — отмена серии")
                await stopper.sleep(60)
                return pair, False, False
            changed = True

        attempts += 1
        if attempts >= max_attempts:
            logger.warning(f"   ⚠ {step_name}: не нашли пару с payout за {max_attempts} попыток")
            return pair, changed, False

        await stopper.sleep(1)


# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Интеграция FlipCore и 48ч окна]
# RU: Загрузка и обновление кеша статистики бэктестов по локальным CSV свечам (48ч).
# EN: Load and periodically recalculate backtest winrates from historical CSV data (48h).
# =====================================================================
def _resolve_stats_file(strategy_mode: Optional[str] = None) -> str:
    """RU: Определение актуального файла статистики по стратегии с fallback."""
    strat = strategy_mode or CFG.get("strategy_mode", "FlipCore")
    if strat == "FlipCore":
        candidates = ["pair_stats_flip_core.json", "pair_stats.json", "pair_stats_flip_core_real.json", "pair_stats_sr_cci.json"]
    elif strat == "SR_CCI":
        candidates = ["pair_stats_sr_cci.json", "pair_stats.json", "pair_stats_classic.json"]
    else:
        candidates = ["pair_stats_classic.json", "pair_stats.json", "pair_stats_sr_cci.json"]

    for cand in candidates:
        if os.path.exists(os.path.join(BASE_DIR, cand)):
            return cand
    return candidates[0]


def _load_pair_stats(min_winrate: float = 50.0, filename: Optional[str] = None):
    target_file = filename or _resolve_stats_file()
    p = os.path.join(BASE_DIR, target_file)
    if not os.path.exists(p):
        if target_file != "pair_stats.json" and os.path.exists(os.path.join(BASE_DIR, "pair_stats.json")):
            target_file = "pair_stats.json"
            p = os.path.join(BASE_DIR, target_file)
        else:
            logger.warning(f"📊 {target_file} не найден — фильтр по истории пока не активен")
            return {}

    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logger.error(f"❌ {target_file} битый: {e} — без фильтра")
        return {}

    good = {}
    for pair, st in data.items():
        wr = None
        if isinstance(st, dict):
            if "winrate" in st:
                wr = float(st["winrate"])
            elif "wr" in st:
                wr = float(st["wr"])
            elif "wins" in st and "losses" in st:
                total = st["wins"] + st["losses"]
                if total > 0:
                    wr = (st["wins"] / total) * 100.0
        elif isinstance(st, (int, float)):
            wr = float(st)

        if wr is not None and wr >= min_winrate:
            good[pair] = wr

    logger.info(f"📊 pair_stats [{target_file}]: {len(good)}/{len(data)} пар с Winrate ≥ {min_winrate:.1f}%")
    return good


def get_pair_winrate(pair: str, strategy_mode: Optional[str] = None) -> Optional[float]:
    """RU: Получение исторического WR для конкретной пары."""
    stats = _load_pair_stats(0.0)
    return stats.get(pair)


async def download_history_candles(client, pair: str, count: int = 400) -> int:
    """RU: Загрузка свечей по паре и добавление в history/{pair}.csv без дубликатов."""
    history_dir = os.path.join(BASE_DIR, "history")
    os.makedirs(history_dir, exist_ok=True)
    filename = os.path.join(history_dir, f"{pair}.csv")

    try:
        candles = await client.get_candles(pair, 60, count)
        if not candles or len(candles) < 30:
            return 0

        existing_ts = set()
        file_exists = os.path.exists(filename)
        if file_exists:
            try:
                with open(filename, "r", encoding="utf-8") as f:
                    reader = csv.reader(f)
                    next(reader, None)
                    for row in reader:
                        if row:
                            existing_ts.add(str(row[0]))
            except Exception:
                file_exists = False

        mode = "a" if file_exists else "w"
        added = 0
        with open(filename, mode, newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if not file_exists:
                writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])

            for c in candles:
                if isinstance(c, dict):
                    ts = str(c.get("time", c.get("timestamp", "")))
                    if ts and ts in existing_ts:
                        continue
                    writer.writerow([ts, c["open"], c["high"], c["low"], c["close"], c.get("volume", 0)])
                    if ts:
                        existing_ts.add(ts)
                    added += 1
                elif isinstance(c, (list, tuple)):
                    ts = str(c[0])
                    if ts and ts in existing_ts:
                        continue
                    vol = c[5] if len(c) > 5 else 0
                    writer.writerow([ts, c[1], c[2], c[3], c[4], vol])
                    if ts:
                        existing_ts.add(ts)
                    added += 1
        return added
    except Exception as e:
        logger.debug(f"download_history_candles({pair}): {e}")
        return 0


async def download_all_history(client, pairs_to_download: Optional[List[str]] = None, delay_sec: float = 1.0) -> int:
    """
    RU: Бережное скачивание истории свечей по валютным парам.
        Пауза delay_sec между парами, чтобы не перегружать IP Pocket Option.
    """
    if pairs_to_download is None:
        try:
            assets = await client.active_assets()
            pairs_to_download = []
            for a in assets:
                if isinstance(a, dict) and a.get("asset_type") == "currency":
                    sym = a.get("symbol", "")
                    if sym and sym not in EXOTIC_BLACKLIST:
                        pairs_to_download.append(sym)
        except Exception as e:
            logger.error(f"❌ Ошибка получения списка пар для истории: {e}")
            return 0

    logger.info(f"📥 [ИСТОРИЯ] Обновление истории по {len(pairs_to_download)} парам (пауза {delay_sec}с между парами)...")
    total_added = 0
    import asyncio
    for i, pair in enumerate(pairs_to_download, 1):
        added = await download_history_candles(client, pair)
        total_added += added
        if i % 10 == 0 or i == len(pairs_to_download):
            logger.info(f"   ...прогресс загрузки: {i}/{len(pairs_to_download)} пар (+{total_added} новых баров)")
        await asyncio.sleep(delay_sec)

    logger.info(f"✅ [ИСТОРИЯ] Загрузка истории завершена (+{total_added} баров)")
    return total_added


async def update_pair_stats_and_history(client, strategy_mode: Optional[str] = None):
    """
    RU: Полный цикл:
        1. Запрос истории свечей с Pocket Option API (пауза 1с между парами).
        2. Индивидуальный бэктест для текущей стратегии (FlipCore / SR_CCI / Classic) за 48ч.
        3. Сохранение pair_stats.
    """
    strat = strategy_mode or CFG.get("strategy_mode", "FlipCore")
    logger.info(f"🔄 [СБОР ДАННЫХ] Запрос истории и расчет бэктеста для стратегии {strat}...")
    await download_all_history(client, delay_sec=1.0)
    update_pair_stats_if_needed(strategy_mode=strat, force=True)


def update_pair_stats_if_needed(strategy_mode: Optional[str] = None, force: bool = False):
    strat = strategy_mode or CFG.get("strategy_mode", "FlipCore")
    if strat == "FlipCore":
        stats_filename = "pair_stats_flip_core.json"
    elif strat == "SR_CCI":
        stats_filename = "pair_stats_sr_cci.json"
    else:
        stats_filename = "pair_stats_classic.json"

    stats_path = os.path.join(BASE_DIR, stats_filename)
    history_dir = os.path.join(BASE_DIR, "history")
    history_real_dir = os.path.join(BASE_DIR, "history_real")

    recalc_interval = float(CFG.get("recalc_interval_sec", 18000))
    if not force and os.path.exists(stats_path) and (time.time() - os.path.getmtime(stats_path)) < recalc_interval:
        logger.info(f"📊 {stats_filename} свежий — пропуск пересчёта")
        return

    logger.info(f"🔄 Запуск индивидуального бэктеста по истории для стратегии: {strat}...")
    stats = {}

    # Окно истории: history_window_hours (по умолчанию 48ч)
    from datetime import datetime, timedelta, timezone
    window_hours = float(CFG.get("history_window_hours", 48))
    history_min = int(CFG.get("history_window_minutes", int(window_hours * 60)))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)

    for directory in [history_dir, history_real_dir]:
        if not os.path.exists(directory):
            continue
        for fname in os.listdir(directory):
            if not fname.endswith(".csv"):
                continue
            pair = fname[:-4]
            fpath = os.path.join(directory, fname)
            candles = []
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    for row in csv.DictReader(f):
                        ts_str = row.get("timestamp", "")
                        if ts_str:
                            try:
                                dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                                if dt < cutoff:
                                    continue
                            except Exception:
                                pass
                        candles.append({
                            "open": float(row["open"]),
                            "high": float(row["high"]),
                            "low": float(row["low"]),
                            "close": float(row["close"])
                        })
            except Exception:
                continue

            if len(candles) < 50:
                continue

            if len(candles) > history_min:
                candles = candles[-history_min:]

            # Запуск бэктеста под выбранную стратегию
            if strat == "FlipCore" and backtest_flip_core:
                wins, losses = backtest_flip_core(candles, CFG)
            elif strat == "SR_CCI":
                wins, losses = backtest_sr_cci(candles, CFG)
            elif strat == "Classic" and backtest_classic:
                wins, losses = backtest_classic(candles, CFG)
            else:
                wins, losses = backtest_sr_cci(candles, CFG)

            total = wins + losses
            if total > 0:
                wr = (wins / total) * 100.0
                stats[pair] = {
                    "wins": wins,
                    "losses": losses,
                    "winrate": round(wr, 2),
                    "total": total
                }

    if stats:
        try:
            with open(stats_path, "w", encoding="utf-8") as f:
                json.dump(stats, f, indent=2, ensure_ascii=False)
            logger.info(f"✅ {stats_filename} сохранён ({len(stats)} пар, окно {window_hours:.0f}ч)")

            # Обновляем также pair_stats.json для совместимости
            gen_path = os.path.join(BASE_DIR, "pair_stats.json")
            with open(gen_path, "w", encoding="utf-8") as f:
                json.dump(stats, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"❌ Ошибка сохранения статистики: {e}")


update_sr_cci_stats_if_needed = update_pair_stats_if_needed


def _filter_pairs_by_stats(pairs: list, min_winrate: Optional[float] = None):
    if not CFG.get("pair_stats_enabled", True):
        return pairs

    threshold = min_winrate if min_winrate is not None else float(CFG.get("pair_stats_min_winrate", 50.0))
    stats_file = _resolve_stats_file()
    good = _load_pair_stats(threshold, filename=stats_file)
    if not good:
        # Попробуем загрузить общий pair_stats.json
        good = _load_pair_stats(threshold, filename="pair_stats.json")
        if not good:
            return pairs

    filtered = [p for p in pairs if p in good]
    if len(filtered) < 2:
        logger.warning(f"⚠ После WR-фильтра осталось {len(filtered)} пар — fallback на топ пар по Winrate")
        all_stats = _load_pair_stats(0.0, filename=stats_file) or _load_pair_stats(0.0, filename="pair_stats.json")
        if all_stats:
            sorted_pairs = sorted([p for p in pairs if p in all_stats], key=lambda x: all_stats.get(x, 0.0), reverse=True)
            if sorted_pairs:
                fallback = sorted_pairs[:max(5, len(pairs))]
                logger.info(f"🔄 Fallback (топ Winrate): {fallback}")
                return fallback
        return pairs

    dropped = [p for p in pairs if p not in good]
    if dropped:
        logger.info(f"📊 [WR-ФИЛЬТР ({threshold:.1f}%)] Отобрано {len(filtered)} пар. Отсеяно {len(dropped)}: {dropped[:5]}{'...' if len(dropped) > 5 else ''}")
    return filtered


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Загрузка доступных OTC и Real активов, фильтрация по рабочим дням и payout.
# EN: Load active OTC and Real currency assets, filter by schedule and live payout.
# =====================================================================
async def load_currency_pairs(client) -> List[str]:
    try:
        assets = await client.active_assets()
    except Exception as e:
        logger.error(f"❌ Ошибка active_assets: {e}")
        return []

    try:
        import pytz
        tz = pytz.timezone(CFG.get("timezone", "Europe/Moscow"))
        now = datetime.now(tz)
        weekday = now.weekday()
    except Exception:
        now = datetime.now()
        weekday = now.weekday()

    forex_open = weekday in CFG.get("forex_trade_days", [0, 1, 2, 3, 4])

    candidates_otc = []
    candidates_real = []

    for a in assets:
        if not isinstance(a, dict):
            continue
        sym = a.get("symbol") or ""
        atype = (a.get("asset_type") or "").lower()
        is_otc = a.get("is_otc", False)
        is_active = a.get("is_active", True)

        if not is_active:
            continue

        if is_otc or sym.endswith("_otc"):
            if atype != "currency" or not sym.endswith("_otc") or sym in EXOTIC_BLACKLIST:
                continue
            candidates_otc.append(("OTC", sym))
            continue

        if not CFG.get("include_real", False) or atype != "currency" or not forex_open or sym in EXOTIC_BLACKLIST:
            continue

        candidates_real.append(("REAL", sym))

    logger.info(f"📋 Кандидатов пар: OTC={len(candidates_otc)}, REAL={len(candidates_real)}")

    pairs = []
    total = len(candidates_otc) + len(candidates_real)
    i = 0

    p_min_otc = CFG.get("payout_min_otc", 80)
    p_max_otc = CFG.get("payout_max_otc", 92)
    p_min_real = CFG.get("payout_min_real", 80)
    p_max_real = CFG.get("payout_max_real", 92)

    for kind, sym in candidates_otc + candidates_real:
        i += 1
        pay = await check_payout(client, sym)
        if pay is None:
            continue

        if kind == "OTC":
            if pay < p_min_otc or pay > p_max_otc:
                continue
        else:
            if pay < p_min_real or pay > p_max_real:
                continue

        pairs.append(sym)
        if i % 15 == 0:
            logger.info(f"   ...проверено {i}/{total} пар")

    otc_in = [p for p in pairs if p.endswith("_otc")]
    real_in = [p for p in pairs if not p.endswith("_otc")]
    logger.info(f"📋 Прошли фильтр payout: {len(pairs)} пар (OTC: {len(otc_in)}, REAL: {len(real_in)})")

    return _filter_pairs_by_stats(pairs, CFG.get("pair_stats_min_winrate", 50.0))
