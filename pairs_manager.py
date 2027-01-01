# PAYOUT_FRESH_FIX_v1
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
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from candles import parse_candle_timestamp
from config_manager import BASE_DIR, CFG, logger
from strategy_sr_cci import backtest_sr_cci
_PAYOUT_CACHE = {}  # [fix] кэш payout (check_payout)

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


async def check_payout(client, asset: str, force: bool = False) -> Optional[float]:
    """RU: Запрос актуального payout через API с кэшированием на 30 сек (force=True — без кэша)."""
    global _PAYOUT_CACHE
    now = time.time()
    if not force and asset in _PAYOUT_CACHE:
        ts, val = _PAYOUT_CACHE[asset]
        if (now - ts) < 30.0 and val is not None:
            return val

    try:
        raw = await client.payout(asset)
        val = parse_payout(raw)
        if val is not None:
            _PAYOUT_CACHE[asset] = (now, val)
        return val
    except Exception:
        if asset in _PAYOUT_CACHE:
            return _PAYOUT_CACHE[asset][1]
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

        live_payout = await check_payout(client, pair, force=True)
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
_STATS_CACHE = {}
_STATS_DETAILS_CACHE = {}
_STATS_CACHE_MTIME = 0
_STATS_CACHE_FILE = ""


def calc_ev(winrate: float, payout: float) -> float:
    """
    RU: Расчет математического ожидания (Expected Value) на $1 ставки:
        EV = (WR / 100) * (payout / 100) - (1 - WR / 100)
    """
    wr_ratio = winrate / 100.0
    payout_ratio = payout / 100.0
    return (wr_ratio * payout_ratio) - (1.0 - wr_ratio)


def _resolve_stats_file(strategy_mode: Optional[str] = None) -> str:
    """RU: Канонический файл статистики по активной стратегии."""
    strat = strategy_mode or CFG.get("strategy_mode", "FlipCore")
    if strat == "FlipCore":
        return "pair_stats_flip_core.json"
    elif strat == "SR_CCI":
        return "pair_stats_sr_cci.json"
    else:
        return "pair_stats_classic.json"


def _get_all_cached_stats(filename: Optional[str] = None) -> dict:
    """RU: Быстрое чтение парсера статистики из памяти RAM с авто-обновлением по mtime файла."""
    global _STATS_CACHE, _STATS_CACHE_MTIME, _STATS_CACHE_FILE, _STATS_DETAILS_CACHE
    target_file = filename or _resolve_stats_file()
    p = os.path.join(BASE_DIR, target_file)

    if not os.path.exists(p):
        if target_file != "pair_stats.json" and os.path.exists(os.path.join(BASE_DIR, "pair_stats.json")):
            target_file = "pair_stats.json"
            p = os.path.join(BASE_DIR, target_file)
        else:
            return {}

    try:
        mtime = os.path.getmtime(p)
        if _STATS_CACHE and _STATS_CACHE_FILE == target_file and _STATS_CACHE_MTIME == mtime:
            return _STATS_CACHE

        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)

        parsed = {}
        parsed_details = {}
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
            if wr is not None:
                parsed[pair] = wr
                parsed_details[pair] = {
                    "winrate": wr,
                    "total": int(st.get("total", st.get("wins", 0) + st.get("losses", 0))) if isinstance(st, dict) else 999,
                    "wins": int(st.get("wins", 0)) if isinstance(st, dict) else 0,
                    "losses": int(st.get("losses", 0)) if isinstance(st, dict) else 0,
                }

        _STATS_CACHE = parsed
        _STATS_DETAILS_CACHE = parsed_details
        _STATS_CACHE_MTIME = mtime
        _STATS_CACHE_FILE = target_file
        return _STATS_CACHE
    except Exception as e:
        logger.error(f"❌ Ошибка чтения {target_file}: {e}")
        return {}


def get_pair_stat_details(pair: str, strategy_mode: Optional[str] = None) -> dict:
    """RU: Получение детальной статистики пары (winrate, total, wins, losses)."""
    target_file = _resolve_stats_file(strategy_mode)
    _get_all_cached_stats(filename=target_file)
    return _STATS_DETAILS_CACHE.get(pair, {})


def _load_pair_stats(min_winrate: Optional[float] = None, filename: Optional[str] = None, verbose: bool = True) -> dict:
    cfg_wr = float(CFG.get("pair_stats_min_winrate", 50.0))
    threshold = float(min_winrate) if (min_winrate is not None and float(min_winrate) > 0.0) else cfg_wr
    target_file = filename or _resolve_stats_file()
    all_stats = _get_all_cached_stats(filename=target_file)
    if not all_stats:
        if verbose:
            logger.warning(f"📊 {target_file} не найден или пуст — фильтр по истории пока не активен")
        return {}

    good = {p: wr for p, wr in all_stats.items() if wr >= threshold}
    if verbose:
        logger.info(f"📊 pair_stats [{target_file}]: {len(good)}/{len(all_stats)} пар с Winrate ≥ {threshold:.1f}%")
    return good


def get_pair_winrate(pair: str, strategy_mode: Optional[str] = None) -> Optional[float]:
    """RU: Получение исторического WR для конкретной пары (из кеша RAM)."""
    target_file = _resolve_stats_file(strategy_mode)
    stats = _get_all_cached_stats(filename=target_file)
    return stats.get(pair)


async def download_history_candles(client, pair: str, count: int = 400) -> int:
    """RU: Загрузка свечей по паре и добавление в CSV с очисткой старше 48ч."""
    target_dir = os.path.join(BASE_DIR, "history") if pair.endswith("_otc") else os.path.join(BASE_DIR, "history_real")
    os.makedirs(target_dir, exist_ok=True)
    filename = os.path.join(target_dir, f"{pair}.csv")

    try:
        candles = await client.get_candles(pair, 60, count)
        if not candles or len(candles) < 30:
            return 0

        window_hours = float(CFG.get("history_window_hours", 48.0))
        cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
        max_candles = int(window_hours * 60)

        existing_rows = {}
        if os.path.exists(filename):
            try:
                with open(filename, "r", encoding="utf-8") as f:
                    header = f.readline()
                    if header:
                        fieldnames = [c.strip() for c in header.strip().split(",")]
                        tail = deque(f, maxlen=max_candles + 600)
                        for row in csv.DictReader(tail, fieldnames=fieldnames):
                            raw_ts = row.get("timestamp")
                            dt = parse_candle_timestamp(raw_ts)
                            if dt and dt < cutoff:
                                continue
                            key = dt.isoformat() if dt else str(raw_ts)
                            existing_rows[key] = {
                                "dt": dt or datetime.min.replace(tzinfo=timezone.utc),
                                "raw_ts": raw_ts,
                                "open": float(row["open"]),
                                "high": float(row["high"]),
                                "low": float(row["low"]),
                                "close": float(row["close"]),
                                "volume": float(row.get("volume", 0) or 0)
                            }
            except Exception:
                pass

        added = 0
        for c in candles:
            if isinstance(c, dict):
                raw_ts = c.get("time", c.get("timestamp"))
                o, h, l, cl = c.get("open"), c.get("high"), c.get("low"), c.get("close")
                v = c.get("volume", 0)
            elif isinstance(c, (list, tuple)):
                raw_ts = c[0]
                o, h, l, cl = c[1], c[2], c[3], c[4]
                v = c[5] if len(c) > 5 else 0
            else:
                continue

            dt = parse_candle_timestamp(raw_ts)
            if dt and dt < cutoff:
                continue
            key = dt.isoformat() if dt else str(raw_ts)
            if key not in existing_rows:
                added += 1
            try:
                existing_rows[key] = {
                    "dt": dt or datetime.min.replace(tzinfo=timezone.utc),
                    "raw_ts": raw_ts,
                    "open": float(o),
                    "high": float(h),
                    "low": float(l),
                    "close": float(cl),
                    "volume": float(v or 0)
                }
            except (ValueError, TypeError):
                continue

        sorted_candles = sorted(existing_rows.values(), key=lambda x: x["dt"])
        if len(sorted_candles) > max_candles:
            sorted_candles = sorted_candles[-max_candles:]

        tmp_path = filename + ".tmp"
        with open(tmp_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
            for item in sorted_candles:
                writer.writerow([
                    item["raw_ts"], item["open"], item["high"], item["low"], item["close"], item["volume"]
                ])
        os.replace(tmp_path, filename)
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
    window_hours = float(CFG.get("history_window_hours", 48))
    history_min = int(window_hours * 60)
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
                    header = f.readline()
                    if not header:
                        continue
                    fieldnames = [c.strip() for c in header.strip().split(",")]
                    tail = deque(f, maxlen=history_min + 600)
                    for row in csv.DictReader(tail, fieldnames=fieldnames):
                        raw_ts = row.get("timestamp")
                        dt = parse_candle_timestamp(raw_ts)
                        if dt and dt < cutoff:
                            continue
                        try:
                            candles.append({
                                "open": float(row["open"]),
                                "high": float(row["high"]),
                                "low": float(row["low"]),
                                "close": float(row["close"])
                            })
                        except (ValueError, KeyError):
                            continue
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

            # Сбрасываем кеш RAM для мгновенного подхвата свежих данных
            global _STATS_CACHE_MTIME
            _STATS_CACHE_MTIME = 0
        except Exception as e:
            logger.error(f"❌ Ошибка сохранения статистики: {e}")


update_sr_cci_stats_if_needed = update_pair_stats_if_needed


def _filter_pairs_by_stats(pairs: list, min_winrate: Optional[float] = None, payouts: Optional[dict] = None) -> list:
    if not CFG.get("pair_stats_enabled", True):
        logger.info("ℹ️ [WR-ФИЛЬТР] Фильтрация по истории отключена в настройках (pair_stats_enabled = False)")
        return pairs

    cfg_wr = float(CFG.get("pair_stats_min_winrate", 50.0))
    threshold_wr = float(min_winrate) if (min_winrate is not None and float(min_winrate) > 0.0) else cfg_wr
    min_ev = float(CFG.get("min_ev", 0.01))
    min_total = int(CFG.get("min_total_trades", 5))
    min_pool_size = int(CFG.get("min_pool_size", 2))
    target_pool_size = int(CFG.get("target_pool_size", 6))

    stats_file = _resolve_stats_file()
    all_stats = _get_all_cached_stats(filename=stats_file)
    if not all_stats and stats_file != "pair_stats.json":
        all_stats = _get_all_cached_stats(filename="pair_stats.json")

    if not all_stats:
        logger.warning(f"⚠ [WR-ФИЛЬТР] Статистика бэктеста {stats_file} пуста или не найдена — фильтр по Winrate не применён")
        return pairs

    accepted = []
    payout_dict = payouts or {}
    cache = globals().get("_PAYOUT_CACHE", {})

    for p in pairs:
        details = get_pair_stat_details(p)
        wr = details.get("winrate", all_stats.get(p))
        total_trades = details.get("total", 0)

        if wr is None or wr < threshold_wr:
            continue

        if total_trades < min_total:
            logger.info(f"[EV-ФИЛЬТР] {p}: WR {wr:.1f}%, total {total_trades} < {min_total} — пропущена")
            continue

        payout = payout_dict.get(p)
        if payout is None and p in cache:
            payout = cache[p][1]

        if payout is not None:
            ev = calc_ev(wr, payout)
            if ev >= min_ev:
                logger.info(f"[EV-ФИЛЬТР] {p}: WR {wr:.1f}%, payout {payout:.0f}%, EV {ev:+.3f} — принята")
                accepted.append((p, ev, wr, total_trades))
            else:
                logger.info(f"[EV-ФИЛЬТР] {p}: WR {wr:.1f}%, payout {payout:.0f}%, EV {ev:+.3f} — пропущена")
        else:
            accepted.append((p, 0.0, wr, total_trades))

    logger.info(
        f"📊 [ФИЛЬТР ПАР] Загружено {len(all_stats)} пар из {stats_file}. "
        f"Подходят под WR ≥ {threshold_wr:.1f}%, total ≥ {min_total}, EV ≥ {min_ev:+.2f}: {len(accepted)}/{len(pairs)} пар"
    )

    final_pool = []
    pool_details = []
    accepted_set = set()

    # 1. Сначала добавляем принятые пары (EV >= min_ev), отсортированные по убыванию EV
    accepted.sort(key=lambda x: (x[1], x[2]), reverse=True)
    for p, ev, wr, tot in accepted[:target_pool_size]:
        final_pool.append(p)
        pool_details.append(f"{p} ({ev:+.3f})")
        accepted_set.add(p)

    # 2. Если одобренных пар меньше target_pool_size (6), добираем по рангу до 6 лучших пар
    if len(final_pool) < target_pool_size:
        needed = target_pool_size - len(final_pool)
        logger.info(
            f"ℹ️ [EV-ФИЛЬТР] Одобрено {len(final_pool)} пар — добор лучших {needed} пар до целевого пула ({target_pool_size}) по рангу EV"
        )

        tier1_strict = []   # WR >= 50% и total >= 5
        tier2_relaxed = []  # WR >= 50% и total >= 1
        tier3_all = []      # остальные доступные пары со статистикой

        for p in pairs:
            if p in accepted_set:
                continue
            details = get_pair_stat_details(p)
            wr = details.get("winrate", all_stats.get(p))
            total_trades = details.get("total", 0)

            if wr is None:
                continue

            default_pay = cache.get(p, (0, 80.0))[1] if p in cache else 80.0
            pay = payout_dict.get(p, default_pay)
            ev = calc_ev(wr, pay)

            if wr >= threshold_wr and total_trades >= min_total:
                tier1_strict.append((p, ev, wr, total_trades))
            elif wr >= threshold_wr and total_trades >= 1:
                tier2_relaxed.append((p, ev, wr, total_trades))
            else:
                tier3_all.append((p, ev, wr, total_trades))

        tier1_strict.sort(key=lambda x: (x[1], x[2]), reverse=True)
        tier2_relaxed.sort(key=lambda x: (x[1], x[2]), reverse=True)
        tier3_all.sort(key=lambda x: (x[1], x[2]), reverse=True)

        added_fallback = 0
        for cand_list in [tier1_strict, tier2_relaxed, tier3_all]:
            for p, ev, wr, tot in cand_list:
                if len(final_pool) >= target_pool_size:
                    break
                if p not in accepted_set:
                    final_pool.append(p)
                    pool_details.append(f"{p} ({ev:+.3f}, fallback)")
                    accepted_set.add(p)
                    added_fallback += 1
            if len(final_pool) >= target_pool_size:
                break

        logger.info(
            f"🔄 [EV-ФИЛЬТР] Fallback: добавлено {added_fallback} пар в пул "
            f"(из {len(tier1_strict)} строгих кандидатов с WR≥{threshold_wr:.0f}%, total≥{min_total})"
        )

    pool_str = ", ".join(pool_details) if pool_details else "пуст"
    logger.info(f"[EV-ФИЛЬТР] Итоговый пул ({len(final_pool)} пар): {pool_str}")
    return final_pool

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
    payout_map = {}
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

        payout_map[sym] = pay
        pairs.append(sym)
        if i % 15 == 0:
            logger.info(f"   ...проверено {i}/{total} пар")

    otc_in = [p for p in pairs if p.endswith("_otc")]
    real_in = [p for p in pairs if not p.endswith("_otc")]
    logger.info(f"📋 Прошли фильтр payout: {len(pairs)} пар (OTC: {len(otc_in)}, REAL: {len(real_in)})")

    min_wr = float(CFG.get("pair_stats_min_winrate", 50.0))
    return _filter_pairs_by_stats(pairs, min_wr, payouts=payout_map)

# =====================================================================
# [Arena.ai Agent / Последовательный сканер с кэшированием]
# RU: Последовательный опрос пар без asyncio.gather с использованием _CANDLES_CACHE.
# EN: Sequential candidate pair scanning (no asyncio.gather) leveraging _CANDLES_CACHE.
# =====================================================================
async def scan_single_candidate(client, pair: str, force_refresh: bool = False) -> dict:
    """RU: Опрос пары: проверка payout + расчет сигнала стратегии (с поддержкой force_refresh)."""
    try:
        from strategy_orchestrator import full_analysis
        pay = await check_payout(client, pair)
        pmin, pmax = get_payout_range(pair)
        if pay is None or pay < pmin or pay > pmax:
            return {"pair": pair, "signal": None, "price": None, "payout": pay, "reason": "BAD_PAYOUT", "wr": 0.0}

        # EV-фильтр на лету перед проверкой стратегии: защита от катастрофического падения payout
        if CFG.get("pair_stats_enabled", True):
            details = get_pair_stat_details(pair)
            wr = details.get("winrate", get_pair_winrate(pair))

            if wr is not None:
                ev = calc_ev(wr, pay)
                min_ev_live = float(CFG.get("min_ev_live", -0.10))
                if ev < min_ev_live:
                    logger.info(f"[EV-ФИЛЬТР] {pair}: WR {wr:.1f}%, payout {pay:.0f}%, EV {ev:+.3f} < {min_ev_live} — отсеяна на лету")
                    return {"pair": pair, "signal": None, "price": None, "payout": pay, "reason": "LOW_EV", "wr": wr}

        signal, price, reason = await full_analysis(client, pair, force_refresh=force_refresh)
        wr = get_pair_winrate(pair) or 0.0
        return {
            "pair": pair,
            "signal": signal,
            "price": price,
            "payout": pay,
            "reason": reason,
            "wr": wr
        }
    except Exception as e:
        logger.debug(f"scan_single_candidate({pair}) error: {e}")
        return {"pair": pair, "signal": None, "price": None, "payout": None, "reason": "ERROR", "wr": 0.0}

async def find_best_signal_sequential(
    client,
    candidate_pairs: list,
    stopper = None,
    **kwargs
) -> Optional[dict]:
    """
    RU: Последовательный перебор пар (без asyncio.gather) с использованием _CANDLES_CACHE.
        Первый круг медленный (6с/пара, наполнение кэша), последующие круги мгновенны (< 30с) или быстры (5 свечей).
    EN: Sequential pair scanning (no asyncio.gather) leveraging _CANDLES_CACHE.
        Initial cycle seeds cache; subsequent cycles are instant or fetch 5 candles only.
    """
    if not candidate_pairs:
        return None

    for pair in candidate_pairs:
        if stopper and hasattr(stopper, "requested") and stopper.requested():
            return None

        probe = await scan_single_candidate(client, pair, force_refresh=True)
        if probe.get("signal") in ("CALL", "PUT"):
            logger.info(
                f"⚡ [СКАНЕР] Найден сигнал на {pair} -> {probe['signal']} @ {probe['price']} "
                f"(WR 48ч: {probe.get('wr', 0.0):.1f}%, Payout: {probe.get('payout')}%)"
            )
            return probe

    return None


find_best_signal_batch = find_best_signal_sequential
