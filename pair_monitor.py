#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pair_monitor.py: Монитор валютных пар с винрейтом, процентом выплат (payout) и рекомендациями.
Real-time asset scanner ranking pairs by winrate, broker payout percentages, and recommendations.

[Arena.ai Agent / Рефакторинг]:
  - RU: Совместимость с модульным analyzer_bot; структурированные двуязычные комментарии.
  - EN: Decoupled import compatibility with modular analyzer_bot; bilingual block comments.
[DeepSeek / Исходный код: PATCH_087]:
  - RU: Агрегация статистики пар (Classic и SR_CCI), 10-минутный кеш выплат, таблица рекомендаций в консоль.
  - EN: Aggregated pair statistics from JSON databases, 10-minute TTL payout caching, ANSI terminal card.
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

# =====================================================================
# [DeepSeek / Исходный код: Пути и параметры фильтрации]
# RU: Константы фильтрации пар: минимальный объем сигналов, порог WR и кеш.
# EN: Asset filtering thresholds: minimum sample size, winrate cutoff, and cache TTL.
# =====================================================================
BASE_DIR = Path(__file__).parent
CLASSIC_STATS = BASE_DIR / "pair_stats_classic.json"
SR_CCI_STATS = BASE_DIR / "pair_stats_sr_cci.json"
PAYOUT_CACHE = BASE_DIR / "pair_payouts.json"
SSID_FILE = os.path.expanduser("~/.po_ssid")

MIN_SIGNALS = 200          # RU: минимум сигналов / EN: minimum sample size
MIN_WR = 50.0              # RU: минимальный WR для показа / EN: minimum winrate cutoff
PAYOUT_TTL = 600           # RU: TTL кеша выплат (10 мин) / EN: payout cache validity in seconds
TOP_N = 20                 # RU: лимит вывода строк / EN: number of top pairs to render


# =====================================================================
# [DeepSeek / Исходный код: Чтение статистики и кеша выплат]
# RU: Загрузка файлов pair_stats, черного списка и локального кеша выплат.
# EN: Load historic stats databases, blacklists, and cached broker payout data.
# =====================================================================
def load_ssid():
    """RU: Загрузка токена SSID. / EN: Read SSID token from env or home directory."""
    s = os.getenv("PO_SSID", "").strip()
    if not s and os.path.exists(SSID_FILE):
        with open(SSID_FILE) as f:
            s = f.read().strip()
    return s


def load_all_stats(path: Path) -> dict:
    """RU: Загрузка БД статистики пар. / EN: Load pair performance JSON file."""
    if not path.exists():
        return {}
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(d, dict):
        return {}
    for p, st in d.items():
        if isinstance(st, dict) and "total" not in st:
            w = int(st.get("wins", 0) or 0)
            l = int(st.get("losses", 0) or 0)
            if w or l:
                st["total"] = w + l
    return d


def get_blacklist() -> set:
    """RU: Загрузка черного списка пар из бота. / EN: Fetch pair blacklist from bot."""
    try:
        import analyzer_bot
        return set(analyzer_bot.EXOTIC_BLACKLIST)
    except Exception:
        return set()


def load_payout_cache() -> dict:
    """RU: Чтение кеша выплат брокера. / EN: Load cached payouts if not expired."""
    if not PAYOUT_CACHE.exists():
        return {}
    try:
        d = json.loads(PAYOUT_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    ts = d.get("_ts", 0)
    if time.time() - ts > PAYOUT_TTL:
        return {}
    return d


# =====================================================================
# [DeepSeek / Исходный код: Асинхронный опрос API выплат]
# RU: Подключение к брокеру и обновление кеша выплат по валютным парам.
# EN: Connect to broker and refresh live payout rates for active pairs.
# =====================================================================
async def refresh_payouts(pairs: list) -> dict:
    """RU: Опрос выплат через API. / EN: Query payouts from broker API and save to cache."""
    try:
        from BinaryOptionsToolsV2 import PocketOptionAsync
        from analyzer_bot import check_payout
    except Exception as e:
        print(f"⚠️ refresh_payouts: {type(e).__name__}: {e}")
        return {}

    ssid = load_ssid()
    if not ssid:
        return {}

    out = {"_ts": time.time()}
    try:
        async with PocketOptionAsync(ssid=ssid) as client:
            for p in pairs:
                try:
                    v = await asyncio.wait_for(check_payout(client, p), timeout=5)
                    if v is not None:
                        out[p] = round(float(v), 1)
                except asyncio.TimeoutError:
                    pass
                except Exception:
                    pass
    except Exception as e:
        print(f"⚠️ refresh_payouts connect: {type(e).__name__}: {e}")
        return {}

    try:
        PAYOUT_CACHE.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return out


# =====================================================================
# [DeepSeek / Исходный код: Отрисовка сводной таблицы в консоль]
# RU: Рендеринг отсортированной таблицы пар с подсветкой и рекомендациями.
# EN: Render sorted pair ranking table with ANSI styling and recommendations.
# =====================================================================
def _dw(s: str) -> int:
    import unicodedata
    w = 0
    for ch in s:
        if unicodedata.east_asian_width(ch) in ("W", "F") or ord(ch) > 0x1F000:
            w += 2
        else:
            w += 1
    return w


def _line(content: str, W: int) -> str:
    import re
    clean = re.sub(r"\033\[[0-9;]*m", "", content)
    pad = max(0, W - _dw(clean))
    return f"║ {content}{' ' * pad} ║"


def render(payouts: dict):
    """RU: Вывод консольной карточки монитора. / EN: Output formatted monitor table to terminal."""
    classic = load_all_stats(CLASSIC_STATS)
    sr_cci = load_all_stats(SR_CCI_STATS)
    blacklist = get_blacklist()

    all_pairs = set(classic.keys()) | set(sr_cci.keys())
    rows = []
    for p in all_pairs:
        c = classic.get(p, {})
        s = sr_cci.get(p, {})
        c_wr = c.get("winrate")
        s_wr = s.get("winrate")
        c_tot = c.get("total", 0)
        s_tot = s.get("total", 0)
        best = max(c_wr or 0, s_wr or 0)
        if best < MIN_WR:
            continue
        if max(c_tot, s_tot) < MIN_SIGNALS:
            continue
        pay = payouts.get(p)
        rows.append({
            "pair": p,
            "classic": c_wr, "sr_cci": s_wr,
            "c_tot": c_tot, "s_tot": s_tot,
            "best": best,
            "payout": pay,
            "blacklist": p in blacklist,
        })

    rows.sort(key=lambda x: x["best"], reverse=True)
    shown = rows[:TOP_N]

    W = 72
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    GRAY = "\033[90m"
    RESET = "\033[0m"

    def wr_str(v):
        if v is None:
            return "—"
        col = GREEN if v >= 52 else (YELLOW if v >= 50 else RED)
        return f"{col}{v:5.1f}%{RESET}"

    def pay_str(v):
        if v is None:
            return "—"
        if v >= 90:
            return f"{GREEN}{v:4.0f}%{RESET}"
        if v >= 88:
            return f"{YELLOW}{v:4.0f}%{RESET}"
        return f"{RED}{v:4.0f}%{RESET}"

    top = "╔" + "═" * (W + 2) + "╗"
    sep = "╠" + "═" * (W + 2) + "╣"
    bot = "╚" + "═" * (W + 2) + "╝"

    ts = payouts.get("_ts", 0)
    age = int(time.time() - ts) if ts else -1
    age_str = f"{age}с" if age >= 0 else "?"
    lines = [
        top,
        _line(f"📊 PAIR MONITOR    Обновлено: {age_str} назад", W),
        sep,
        _line(f"{'PAIR':22} {'Classic':>9} {'SR_CCI':>9} {'Сигн.':>6} {'Pay':>6}  {'Рекомендация':<18}", W),
        _line("-" * W, W),
    ]

    n_blacklist_shown = 0
    n_payout_ok = 0
    for r in shown:
        p = r["pair"]
        marker = " [BL]" if r["blacklist"] else ""
        if r["blacklist"]:
            n_blacklist_shown += 1
        pair_label = p + marker
        if len(pair_label) > 22:
            pair_label = pair_label[:21] + "."

        c_wr, s_wr, pay = r["classic"], r["sr_cci"], r["payout"]
        if r["blacklist"]:
            rec = "BLACKLIST"
        elif pay is not None and pay < 90:
            rec = "⚠️ payout <90"
        elif c_wr is not None and s_wr is not None and c_wr >= 52 and s_wr >= 52:
            rec = "ОБА ⭐⭐"
        elif c_wr is not None and c_wr >= 52 and (s_wr is None or s_wr < 50):
            rec = "Classic ⭐"
        elif s_wr is not None and s_wr >= 52 and (c_wr is None or c_wr < 50):
            rec = "SR_CCI ⭐"
        elif (c_wr or 0) >= 50 and (s_wr or 0) >= 50:
            rec = "пограничная"
        else:
            rec = "—"

        if not r["blacklist"] and pay is not None and pay >= 90:
            n_payout_ok += 1

        tot_label = f"{max(r['c_tot'], r['s_tot'])}"
        lines.append(_line(
            f"{pair_label:22} {wr_str(c_wr):>9} {wr_str(s_wr):>9} {tot_label:>6} {pay_str(pay):>6}  {rec:<18}",
            W,
        ))

    if len(rows) > TOP_N:
        lines.append(_line(f"... и ещё {len(rows) - TOP_N} пар", W))

    lines.append(sep)
    lines.append(_line(
        f"Всего (≥{MIN_SIGNALS} сигн., WR≥{MIN_WR:.0f}%): {len(rows)}  |  "
        f"payout ≥90%: {n_payout_ok}  |  в блэклисте: {n_blacklist_shown}",
        W,
    ))
    lines.append(bot)
    print("\n".join(lines))


# =====================================================================
# [DeepSeek / Исходный код: Главная точка входа pair_monitor]
# RU: Сбор пар-кандидатов, обновление кеша при необходимости и рендер.
# EN: Collect candidate pairs, refresh cache if needed, and render table.
# =====================================================================
def main():
    classic = load_all_stats(CLASSIC_STATS)
    sr_cci = load_all_stats(SR_CCI_STATS)
    all_pairs = set(classic.keys()) | set(sr_cci.keys())
    candidates = []
    for p in all_pairs:
        c = classic.get(p, {})
        s = sr_cci.get(p, {})
        c_wr = c.get("winrate") or 0
        s_wr = s.get("winrate") or 0
        c_tot = c.get("total", 0)
        s_tot = s.get("total", 0)
        if max(c_wr, s_wr) >= MIN_WR and max(c_tot, s_tot) >= MIN_SIGNALS:
            candidates.append(p)

    payouts = load_payout_cache()
    if not payouts and candidates:
        payouts = asyncio.run(refresh_payouts(candidates))
    elif candidates and payouts:
        missing = [p for p in candidates if p not in payouts]
        if missing:
            extra = asyncio.run(refresh_payouts(missing))
            if extra:
                payouts.update(extra)
                payouts["_ts"] = extra.get("_ts", payouts.get("_ts", 0))

    render(payouts)


if __name__ == "__main__":
    main()
