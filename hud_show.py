#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hud_show.py: Рендер HUD из hud.json для внешних терминалов (tmux, watch).
Standalone HUD dashboard viewer reading state from hud.json for terminal split views.

[Arena.ai Agent / Патч: Отображение адаптива в HUD]:
  - RU: Поддержка отрисовки адаптивной лестницы (adaptive_step, adaptive_bet, adaptive_series_pnl);
        двуязычные комментарии к блокам.
  - EN: Supported rendering of adaptive ladder steps and metrics; bilingual block comments.
[DeepSeek / Исходный код: PATCH_013, PATCH_040, PATCH_042]:
  - RU: Парсинг JSON-файла метрик, расчет ширины терминальной рамки, тайминги обновления.
  - EN: Metrics JSON parser, terminal frame width alignment, refresh latency indicators.
"""
import json
import sys
import time
from pathlib import Path

HUD_JSON = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("hud.json")

# =====================================================================
# [DeepSeek / Исходный код: ANSI-цвета и стили]
# RU: Таблица цветов ANSI и вспомогательные функции форматирования.
# EN: ANSI color escape sequences and threshold coloration logic.
# =====================================================================
RESET = "\033[0m"
BOLD = "\033[1m"
CYAN = "\033[96m"
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
MAGENTA = "\033[95m"
GRAY = "\033[90m"


def _wr_color(wr: float) -> str:
    """RU: Цвет для винрейта. / EN: Color coding for winrate."""
    if wr >= 55.0:
        return GREEN
    if wr >= 45.0:
        return YELLOW
    return RED


def _delta_color(delta: float) -> str:
    """RU: Цвет для просадки. / EN: Color coding for drawdown."""
    if delta > 0:
        return GREEN
    if delta < 0:
        return RED
    return GRAY


# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Отрисовка адаптива]
# RU: Главная функция рендеринга карточки HUD из файла json.
# EN: Main execution function rendering HUD dashboard card from disk json.
# =====================================================================
def main():
    if not HUD_JSON.exists():
        print("⏳ Ожидание hud.json... (файл не найден)")
        sys.exit(0)

    try:
        data = json.loads(HUD_JSON.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"❌ Ошибка чтения hud.json: {e}")
        sys.exit(1)

    W = 46

    def _display_width(s: str) -> int:
        import unicodedata
        width = 0
        for ch in s:
            if unicodedata.east_asian_width(ch) in ('W', 'F'):
                width += 2
            elif ord(ch) > 0x1F000:
                width += 2
            else:
                width += 1
        return width

    def _line(content: str) -> str:
        import re
        clean = re.sub(r"\033\[[0-9;]*m", "", content)
        pad = W - _display_width(clean)
        if pad < 0:
            pad = 0
        return f"║ {content}{' ' * pad} ║"

    lines = []
    lines.append("╔" + "═" * (W + 2) + "╗")

    # [DeepSeek / Исходный код: Заголовок и аптайм]
    title = f"{BOLD}{CYAN}{data.get('title', '📊 POCKET OPTION ANALYZER')}{RESET}"
    if data.get("double_mode"):
        title += f" {MAGENTA}[УДВОЕНИЕ]{RESET}"
    lines.append(_line(title))

    strat = data.get("strategy_mode", "")
    if strat:
        lines.append(_line(f"Стратегия:   {BOLD}{YELLOW}{strat}{RESET}"))

    st_time = data.get("start_time_str", "")
    st_tz = data.get("start_tz_str", "")
    up_str = data.get("uptime_str", "")
    if st_time and st_time != "-":
        tz_label = f" ({st_tz})" if st_tz else ""
        lines.append(_line(f"Старт:       {st_time}{tz_label}"))
        lines.append(_line(f"Работает:    {up_str}"))

    lines.append("╠" + "═" * (W + 2) + "╣")

    # [DeepSeek / Исходный код: Статистика серий и сделок]
    ws = data.get("wr_series", 0)
    ws_color = _wr_color(ws)
    lines.append(_line(
        f"WR (серии):  {ws_color}{BOLD}{ws:5.1f}%{RESET}  "
        f"{GREEN}✅{RESET} {data.get('total_wins', 0)} / {RED}❌{RESET} {data.get('total_losses', 0)}"
    ))

    wt = data.get("wr_trades", 0)
    wt_color = _wr_color(wt)
    ties = data.get("ties", 0)
    ties_str = f" / {YELLOW}⚪{RESET} {ties}" if ties > 0 else ""
    lines.append(_line(
        f"WR (сделки): {wt_color}{BOLD}{wt:5.1f}%{RESET}  "
        f"{GREEN}✅{RESET} {data.get('win_trades', 0)} / {RED}❌{RESET} {data.get('loss_trades', 0)}{ties_str}"
    ))

    lines.append("╠" + "═" * (W + 2) + "╣")

    # [DeepSeek / Исходный код: Баланс, PnL и лимиты рисков]
    balance = data.get("balance", 0)
    lines.append(_line(f"Баланс:      {BOLD}${balance:.2f}{RESET}"))

    pnl = data.get("pnl", 0)
    start_bal = data.get("start_balance", 0)
    tp_target = data.get("take_profit_target")
    if start_bal > 0:
        if pnl > 0:
            pnl_color = "\033[94m"
            pnl_str = f"+${pnl:.2f}"
        elif pnl < 0:
            pnl_color = "\033[91m"
            pnl_str = f"-${abs(pnl):.2f}"
        else:
            pnl_color = GRAY
            pnl_str = "$0.00"
        if tp_target and tp_target > 0:
            if pnl >= tp_target:
                lines.append(_line(f"PnL (старт): {GREEN}{pnl_str} (ЦЕЛЬ ВЫПОЛНЕНА!){RESET}"))
            else:
                lines.append(_line(f"PnL (старт): {pnl_color}{pnl_str}{RESET} / цель +${tp_target:.2f}"))
        else:
            lines.append(_line(f"PnL (старт): {pnl_color}{pnl_str}{RESET}"))

    ref = data.get("ref_balance", 0)
    lines.append(_line(f"Ref:         ${ref:.2f}"))

    dd = data.get("drawdown_threshold", 0)
    dd_pct = data.get("drawdown_pct", 0)
    bal = data.get("balance", 0)
    cushion = max(0.0, bal - dd)
    if dd > 0 and bal <= dd:
        dd_disp = f"{RED}${dd:.2f} (ПРОСАДКА! СТОП){RESET}"
    elif dd_pct < 0:
        dd_disp = f"{GREEN}${dd:.2f} (+{abs(dd_pct):.1f}%, запас ${cushion:.2f}){RESET}"
    elif dd_pct > 0:
        dd_disp = f"{YELLOW}${dd:.2f} (-{dd_pct:.1f}%, запас ${cushion:.2f}){RESET}"
    else:
        dd_disp = f"{GREEN}${dd:.2f} (запас ${cushion:.2f}){RESET}"
    lines.append(_line(f"Просадка:    {dd_disp}"))

    next_ref = data.get("next_ref", 0)
    lines.append(_line(f"Следующая:   ${next_ref:.2f}"))

    lines.append("╠" + "═" * (W + 2) + "╣")

    att = data.get("wins_by_attempt", {})
    max_steps = data.get("adaptive_max_steps", None)
    if not max_steps:
        try:
            from config_manager import CFG
            max_steps = int(CFG.get("adaptive_max_steps", CFG.get("geometric_max_steps", CFG.get("martingale_steps_count", 13))))
        except Exception:
            max_steps = max([int(k) for k in att.keys()] + [13]) if att else 13

    if att or max_steps:
        items = [f"{k}:{att.get(str(k), att.get(k, 0))}" for k in range(1, max_steps + 1)]
        prefix1 = "По попыткам: "
        prefix2 = "             "
        cur = prefix1
        for it in items:
            sep = ", " if cur not in (prefix1, prefix2) else ""
            candidate = cur + sep + it
            if _display_width(candidate) <= W:
                cur = candidate
            else:
                lines.append(_line(cur))
                cur = prefix2 + it
        if cur.strip():
            lines.append(_line(cur))

    # [Arena.ai Agent / Патч: Отображение статуса активной серии и шага]
    cur_series = data.get("current_series", data.get("total_series", 0) + 1)
    series_step = data.get("series_step", data.get("adaptive_series_trades", 0) + 1)
    ad_step = data.get("adaptive_step", 1)
    ad_bet = data.get("adaptive_bet", 1.0)
    ad_pnl = data.get("adaptive_series_pnl", 0.0)

    ratio = ad_step / max(max_steps, 1)
    step_col = GREEN if ratio <= 0.35 else (YELLOW if ratio <= 0.65 else RED)

    lines.append(_line(f"Серия / Шаг: {BOLD}{YELLOW}Серия #{cur_series} | Шаг {series_step}{RESET}"))
    lines.append(_line(f"Ступень:     {step_col}{BOLD}{ad_step}/{max_steps}{RESET} (${ad_bet:.2f})"))
    if ad_pnl != 0.0:
        pnl_col = GREEN if ad_pnl > 0 else RED
        lines.append(_line(f"PnL серии:   {pnl_col}{ad_pnl:+.2f}${RESET} (цель > 0)"))

    lines.append(_line(f"Серий (закр):{data.get('total_series', 0)} (✅ {data.get('total_wins', 0)} / ❌ {data.get('total_losses', 0)})"))
    max_tr = data.get("max_trades")
    if max_tr:
        lines.append(_line(f"Сделок:      {data.get('total_trades', 0)} / {max_tr}"))
    else:
        lines.append(_line(f"Сделок:      {data.get('total_trades', 0)}"))
    lines.append(_line(f"Пропусков:   {data.get('total_skips', 0)}"))
    lines.append(_line(f"Смен пар:    {data.get('total_pair_changes', 0)}"))

    lines.append("╚" + "═" * (W + 2) + "╝")

    print("\n".join(lines))

    # [DeepSeek / Исходный код: Проверка актуальности данных]
    ts = data.get("timestamp", 0)
    if ts > 0:
        age = time.time() - ts
        if age > 60:
            print(f"\n{GRAY}⚠️ Обновлено {age:.0f} сек назад{RESET}")
        else:
            print(f"\n{GRAY}✓ Обновлено {age:.0f} сек назад{RESET}")


if __name__ == "__main__":
    main()
