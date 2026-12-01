#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
flip_core_real.py: Тестирование Flip Core с реальной логикой экспирации брокера PocketOption.
Flip Core backtesting tool simulating exact broker expiration mechanics (entry=close, exit=close+1).

[Arena.ai Agent / Рефакторинг]:
  - RU: Структурированные двуязычные комментарии к блокам.
  - EN: Structured bilingual block comments.
[DeepSeek / Исходный код: Flip Core PocketOption]:
  - RU: Расчет линии UT Bot Wilder ATR, поиск сигналов разворота и симуляция серий догонов без оверлапа.
  - EN: UT Bot Wilder ATR computation, trend flip detection, and non-overlapping martingale simulation.
"""
import csv
import json
import time
from pathlib import Path

# =====================================================================
# [DeepSeek / Исходный код: Конфигурация и параметры]
# RU: Константы стратегии Flip Core и пути к истории котировок.
# EN: Flip Core parameters and historical dataset filesystem paths.
# =====================================================================
BASE = Path(__file__).parent
STATS = BASE / "pair_stats_flip_core_real.json"
DIRS = [BASE / "history", BASE / "history_real"]

ATR_MULT = 1.0
ATR_PERIOD = 14
DOGONS = 5
WINDOW = 1440
MIN_SIG = 10
EPS = 1e-12


# =====================================================================
# [DeepSeek / Исходный код: Чтение свечей и индикатор UT line]
# RU: Парсер CSV и алгоритм расчета скользящего трейлинг-стопа.
# EN: CSV candle reader and dynamic trailing stop UT line calculator.
# =====================================================================
def load(csv_path: Path) -> list:
    """RU: Загрузка свечей из CSV. / EN: Read candles from CSV file."""
    out = []
    try:
        with open(csv_path, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                try:
                    out.append({k: float(r[k]) for k in ("open", "high", "low", "close")})
                except Exception:
                    pass
    except Exception as e:
        print(f"WARN {csv_path.name}: {e}")
    return out


def ut_line(c: list, period: int = 14, mult: float = 1.0) -> list:
    """RU: Расчет линии скользящего стопа UT Bot. / EN: UT Bot dynamic trailing stop line."""
    n = len(c)
    if n == 0:
        return []
    ts = [None] * n
    atr = c[0]["high"] - c[0]["low"]
    ts[0] = c[0]["close"] - atr * mult
    for i in range(1, n):
        h, l = c[i]["high"], c[i]["low"]
        cl, pc = c[i]["close"], c[i - 1]["close"]
        tr = max(h - l, abs(h - pc), abs(l - pc))
        atr = (atr * (period - 1) + tr) / period
        loss = atr * mult
        prev = ts[i - 1]
        if cl > prev and pc > prev:
            ts[i] = max(prev, cl - loss)
        elif cl < prev and pc < prev:
            ts[i] = min(prev, cl + loss)
        elif cl > prev:
            ts[i] = cl - loss
        else:
            ts[i] = cl + loss
    return ts


def flips(c: list, ts: list) -> list:
    """RU: Поиск точек разворота линии UT Bot. / EN: Identify trend flip crossover points."""
    out = []
    for i in range(1, len(c)):
        if ts[i - 1] is None or ts[i] is None:
            continue
        if c[i - 1]["close"] < ts[i - 1] and c[i]["close"] > ts[i]:
            out.append((i, "CALL"))
        elif c[i - 1]["close"] > ts[i - 1] and c[i]["close"] < ts[i]:
            out.append((i, "PUT"))
    return out


# =====================================================================
# [DeepSeek / Исходный код: Симуляция сделок]
# RU: Моделирование экспираций по ценам закрытия с серией догонов.
# EN: Simulate binary option trades at bar closes with martingale retries.
# =====================================================================
def simulate(c: list, fl: list) -> dict:
    """RU: Симуляция сделок по логике брокера. / EN: Simulate deals using broker mechanics."""
    n = len(c)
    K = DOGONS
    w_first = l_first = 0
    s_w = s_l = 0
    wb = [0] * (K + 2)
    last_fin = -1

    for (i_sig, side) in fl:
        if i_sig <= last_fin:
            continue
        sign = 1 if side == "CALL" else -1
        won = False
        first = "loss"

        for attempt in range(1, K + 2):
            entry = i_sig + attempt - 1
            exit_idx = entry + 1
            if exit_idx >= n:
                break
            d = (c[exit_idx]["close"] - c[entry]["close"]) * sign
            if d > EPS:
                if attempt == 1:
                    first = "win"
                won = True
                last_fin = exit_idx
                wb[attempt] += 1
                break
            else:
                last_fin = exit_idx

        if first == "win":
            w_first += 1
        else:
            l_first += 1
        if won:
            s_w += 1
        else:
            s_l += 1

    return {
        "wins": w_first,
        "losses": l_first,
        "total": w_first + l_first,
        "series_wins": s_w,
        "series_losses": s_l,
        "series_total": s_w + s_l,
        "wins_by_attempt": {str(i): v for i, v in enumerate(wb) if i > 0},
    }


# =====================================================================
# [DeepSeek / Исходный код: Главная точка входа flip_core_real]
# RU: Пакетный прогон по CSV и запись pair_stats_flip_core_real.json.
# EN: Batch backtesting over CSV files and writing JSON stats database.
# =====================================================================
def main():
    print("flip_core_real.py — PocketOption логика (close-entry)")
    stats = {}
    t0 = time.time()
    for d in DIRS:
        if not d.exists():
            continue
        for p in sorted(d.glob("*.csv")):
            pair = p.stem
            tp = time.time()
            c = load(p)
            if len(c) > WINDOW:
                c = c[-WINDOW:]
            if len(c) < ATR_PERIOD + 10:
                continue
            ts = ut_line(c, ATR_PERIOD, ATR_MULT)
            fl = flips(c, ts)
            if len(fl) < MIN_SIG:
                continue
            r = simulate(c, fl)
            if r["total"] < MIN_SIG:
                continue
            wr = round(r["wins"] / r["total"] * 100, 2) if r["total"] else 0
            swr = round(r["series_wins"] / r["series_total"] * 100, 2) if r["series_total"] else 0
            payout_val = 85.0
            r_ratio = payout_val / 100.0
            ev_single = round((wr / 100.0 * r_ratio - (1.0 - wr / 100.0)) * 100.0, 2)
            be_single = round((1.0 / (1.0 + r_ratio)) * 100.0, 1)
            stats[pair] = {
                **r,
                "winrate": wr,
                "series_winrate": swr,
                "ev_pct": ev_single,
                "be_wr": be_single,
            }
            print(f"  {pair:22} trade={wr:5.1f}% (EV {ev_single:+.1f}%)  series={swr:5.1f}% ({r['series_wins']}/{r['series_total']}) [{time.time()-tp:.1f}s]")

    if not stats:
        print("ERR")
        return
    STATS.write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nOK {len(stats)} pairs → {STATS.name}, {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
