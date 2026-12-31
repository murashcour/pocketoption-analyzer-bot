# -*- coding: utf-8 -*-
"""
hud.py: Консольный HUD и экспорт метрик в JSON (WR, баланс, просадка, аптайм, адаптив).
Terminal HUD card renderer and metrics exporter for live session monitoring.

[Arena.ai Agent / Патч: Отображение адаптивной лестницы]:
  - RU: Визуализация шагов адаптивной лестницы x1.3, текущей ставки и PnL текущей серии в HUD и JSON.
  - EN: Visualization of adaptive x1.3 ladder step, current bet, and series PnL in console HUD and JSON.
[DeepSeek / Исходный код: PATCH_006, PATCH_007, PATCH_008, PATCH_013, PATCH_016, PATCH_042]:
  - RU: Отрисовка ANSI-карточки в консоль, учет ширины эмодзи, статистика по попыткам, экспорт hud.json.
  - EN: ANSI card console formatting, emoji display width calculation, attempts breakdown, JSON persistence.
"""
from typing import Optional


# =====================================================================
# [DeepSeek / Исходный код: PATCH_007]
# RU: Расчет визуальной ширины символов Unicode (эмодзи и CJK = 2, обычные = 1).
# EN: Visual character width calculation accounting for wide emojis and CJK glyphs.
# =====================================================================
def _display_width(s: str) -> int:
    """RU: Возвращает визуальную ширину строки. / EN: Returns visual string width."""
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


# =====================================================================
# [DeepSeek / Исходный код: ANSI-цвета и форматирование]
# RU: Цветовые схемы и хелперы форматирования времени и метрик.
# EN: ANSI color escape codes and formatting helpers for timestamps and metrics.
# =====================================================================
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[96m"
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
BLUE = "\033[94m"
MAGENTA = "\033[95m"
WHITE = "\033[97m"
GRAY = "\033[90m"


def _wr_color(wr: float) -> str:
    """RU: Цвет для WR (>55 green, 45-55 yellow, <45 red). / EN: Color palette for winrate."""
    if wr >= 55.0:
        return GREEN
    if wr >= 45.0:
        return YELLOW
    return RED


def _delta_color(delta: float) -> str:
    """RU: Цвет для дельты баланса. / EN: Color palette for balance delta."""
    if delta > 0:
        return GREEN
    if delta < 0:
        return RED
    return GRAY


def _fmt_uptime(sec: int) -> str:
    """RU: Форматирование аптайма (PATCH_042). / EN: Format uptime seconds into human string."""
    if sec < 0:
        sec = 0
    if sec < 60:
        return f"{sec}с"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m}м {s:02d}с"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}ч {m:02d}м"
    d, h = divmod(h, 24)
    return f"{d}д {h}ч {m:02d}м"


# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Интеграция адаптива]
# RU: Рендер текстовой HUD карточки со статистикой сессий и адаптивной лестницей.
# EN: Render textual HUD dashboard with session statistics and adaptive ladder status.
# =====================================================================
def render_hud(
    state,
    balance: float,
    ref_balance: float,
    drawdown_threshold: float,
    next_ref: float,
    double_mode: bool = False,
) -> str:
    """
    RU: Рендер HUD-карточки в консоль.
    EN: Render terminal HUD card displaying session performance.
    """
    series_wr = 0.0
    if state.total_series > 0:
        series_wr = (state.total_wins / state.total_series) * 100

    _denom = state.win_trades + state.loss_trades
    trade_wr = (state.win_trades / _denom * 100) if _denom > 0 else 0.0

    start_bal = getattr(state, "start_balance", 0.0)
    pnl = balance - start_bal if start_bal > 0 else 0.0

    if pnl > 0:
        pnl_color = "\033[94m"
    elif pnl < 0:
        pnl_color = "\033[91m"
    else:
        pnl_color = GRAY

    dd_pct = 0.0
    if ref_balance > 0:
        dd_pct = ((ref_balance - balance) / ref_balance) * 100

    wr_series_color = _wr_color(series_wr)
    wr_trade_color = _wr_color(trade_wr)
    dd_color = _delta_color(-dd_pct) if dd_pct > 0 else GRAY

    double_str = ""
    if double_mode:
        double_str = f" {MAGENTA}[УДВОЕНИЕ]{RESET}"

    W = 46

    def _line(content: str) -> str:
        import re
        clean = re.sub(r"\033\[[0-9;]*m", "", content)
        pad = W - _display_width(clean)
        if pad < 0:
            pad = 0
        return f"║ {content}{' ' * pad} ║"

    lines = []
    lines.append("╔" + "═" * (W + 2) + "╗")
    lines.append(_line(f"{BOLD}{CYAN}📊 POCKET OPTION ANALYZER{RESET}{double_str}"))

    strat = getattr(state, "strategy_mode", None)
    if strat:
        lines.append(_line(f"Стратегия:   {BOLD}{YELLOW}{strat}{RESET}"))

    lines.append("╠" + "═" * (W + 2) + "╣")

    lines.append(_line(
        f"WR (серии):  {wr_series_color}{BOLD}{series_wr:5.1f}%{RESET}  "
        f"{GREEN}✅{RESET} {state.total_wins} / {RED}❌{RESET} {state.total_losses}"
    ))
    lines.append(_line(
        f"WR (сделки): {wr_trade_color}{BOLD}{trade_wr:5.1f}%{RESET}  "
        f"{GREEN}✅{RESET} {state.win_trades} / {RED}❌{RESET} {state.loss_trades}"
    ))

    lines.append("╠" + "═" * (W + 2) + "╣")

    lines.append(_line(f"Баланс:      {BOLD}${balance:.2f}{RESET}"))
    if start_bal > 0:
        pnl_str = f"+${pnl:.2f}" if pnl > 0 else f"-${abs(pnl):.2f}" if pnl < 0 else "$0.00"
        tp_target = None
        try:
            from execution_engine import calc_take_profit_target
            from config_manager import CFG
            tp_target, _ = calc_take_profit_target(start_bal, CFG)
        except Exception:
            pass

        if tp_target and tp_target > 0:
            if pnl >= tp_target:
                lines.append(_line(f"PnL (старт): {GREEN}{pnl_str} (ЦЕЛЬ ВЫПОЛНЕНА!){RESET}"))
            else:
                lines.append(_line(f"PnL (старт): {pnl_color}{pnl_str}{RESET} / цель +${tp_target:.2f}"))
        else:
            lines.append(_line(f"PnL (старт): {pnl_color}{pnl_str}{RESET}"))
    lines.append(_line(f"Ref:         ${ref_balance:.2f}"))
    if ref_balance > 0:
        cushion = max(0.0, balance - drawdown_threshold)
        if drawdown_threshold > 0 and balance <= drawdown_threshold:
            dd_line = f"{RED}${drawdown_threshold:.2f} (ПРОСАДКА! СТОП){RESET}"
        elif balance < ref_balance:
            dd_pct = ((ref_balance - balance) / ref_balance) * 100
            dd_line = f"{YELLOW}${drawdown_threshold:.2f} (-{dd_pct:.1f}%, запас ${cushion:.2f}){RESET}"
        else:
            surplus = ((balance - ref_balance) / ref_balance) * 100
            dd_line = f"{GREEN}${drawdown_threshold:.2f} (+{surplus:.1f}%, запас ${cushion:.2f}){RESET}"
    else:
        dd_line = f"${drawdown_threshold:.2f}"
    lines.append(_line(f"Просадка:    {dd_line}"))
    lines.append(_line(f"Следующая:   ${next_ref:.2f}"))

    lines.append("╠" + "═" * (W + 2) + "╣")

    att = getattr(state, "wins_by_attempt", {})
    max_steps = getattr(state, "max_steps", None)
    if not max_steps:
        try:
            from config_manager import CFG
            max_steps = int(CFG.get("adaptive_max_steps", CFG.get("geometric_max_steps", CFG.get("martingale_steps_count", 13))))
        except Exception:
            max_steps = max([int(k) for k in att.keys()] + [13]) if att else 13

    if att or max_steps:
        items = [f"{k}:{att.get(k, att.get(str(k), 0))}" for k in range(1, max_steps + 1)]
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

    # [Arena.ai Agent / Патч: Статус активной серии и адаптивной лестницы]
    cur_series = state.total_series + 1
    series_step = getattr(state, "adaptive_series_trades", 0) + 1
    ad_step = getattr(state, "adaptive_step", 1)
    ad_bet = getattr(state, "adaptive_bet", 1.0)
    ad_pnl = getattr(state, "adaptive_series_pnl", 0.0)

    ratio = ad_step / max(max_steps, 1)
    step_col = GREEN if ratio <= 0.35 else (YELLOW if ratio <= 0.65 else RED)

    lines.append(_line(f"Серия / Шаг: {BOLD}{YELLOW}Серия #{cur_series} | Шаг {series_step}{RESET}"))
    lines.append(_line(f"Ступень:     {step_col}{BOLD}{ad_step}/{max_steps}{RESET} (${ad_bet:.2f})"))
    if ad_pnl != 0.0:
        pnl_col = GREEN if ad_pnl > 0 else RED
        lines.append(_line(f"PnL серии:   {pnl_col}{ad_pnl:+.2f}${RESET} (цель > 0)"))

    lines.append(_line(f"Серий (закр):{state.total_series} (✅ {state.total_wins} / ❌ {state.total_losses})"))
    lines.append(_line(f"Сделок:      {state.total_trades}"))
    lines.append(_line(f"Пропусков:   {state.total_skips}"))
    lines.append(_line(f"Смен пар:    {state.total_pair_changes}"))

    lines.append("╚" + "═" * (W + 2) + "╝")

    return "\n".join(lines)


# =====================================================================
# [DeepSeek / Исходный код: PATCH_013] + [Arena.ai Agent / Экспорт адаптива]
# RU: Сериализация состояния трейдера и адаптивных полей в hud.json.
# EN: Persist live trader state and adaptive ladder metrics to hud.json.
# =====================================================================
def save_hud_to_json(
    state,
    balance: float,
    ref_balance: float,
    drawdown_threshold: float,
    next_ref: float,
    path: str = "hud.json",
    double_mode: bool = False,
):
    """RU: Сохраняет HUD в JSON. / EN: Save HUD state to JSON file."""
    import json
    import time

    series_wr = (state.total_wins / state.total_series * 100) if state.total_series else 0.0
    _denom = state.win_trades + state.loss_trades
    trade_wr = (state.win_trades / _denom * 100) if _denom > 0 else 0.0
    dd_pct = ((ref_balance - balance) / ref_balance * 100) if ref_balance > 0 else 0.0

    start_bal = getattr(state, "start_balance", 0.0)
    pnl = balance - start_bal if start_bal > 0 else 0.0

    tp_target = None
    tp_desc = "выкл"
    if start_bal > 0:
        try:
            from execution_engine import calc_take_profit_target
            from config_manager import CFG
            tp_target, tp_desc = calc_take_profit_target(start_bal, CFG)
        except Exception:
            pass

    start_ts = getattr(state, "start_timestamp", 0) or 0
    tz_offset_h = getattr(state, "tz_offset_hours", 3)
    if start_ts > 0:
        from datetime import datetime, timezone, timedelta
        _tz = timezone(timedelta(hours=tz_offset_h))
        start_time_str = datetime.fromtimestamp(start_ts, tz=_tz).strftime("%d.%m %H:%M")
        start_tz_str = "МСК" if tz_offset_h == 3 else f"UTC{tz_offset_h:+d}"
        uptime_sec = int(time.time() - start_ts)
        uptime_str = _fmt_uptime(uptime_sec)
    else:
        start_time_str = "-"
        start_tz_str = ""
        uptime_str = "-"

    max_steps = getattr(state, "max_steps", None)
    if not max_steps:
        try:
            from config_manager import CFG
            max_steps = int(CFG.get("adaptive_max_steps", CFG.get("geometric_max_steps", CFG.get("martingale_steps_count", 13))))
        except Exception:
            max_steps = 13

    att_dict = getattr(state, "wins_by_attempt", {})
    export_attempts = {k: att_dict.get(k, att_dict.get(str(k), 0)) for k in range(1, max_steps + 1)}

    data = {
        "timestamp": time.time(),
        "pnl": round(pnl, 2),
        "take_profit_target": round(tp_target, 2) if tp_target is not None else None,
        "take_profit_desc": tp_desc,
        "start_time_str": start_time_str,
        "start_tz_str": start_tz_str,
        "uptime_str": uptime_str,
        "start_balance": round(start_bal, 2),
        "double_mode": double_mode,
        "strategy_mode": getattr(state, "strategy_mode", "FlipCore"),
        "wr_series": round(series_wr, 1),
        "wr_trades": round(trade_wr, 1),
        "total_series": state.total_series,
        "total_wins": state.total_wins,
        "total_losses": state.total_losses,
        "total_trades": state.total_trades,
        "win_trades": state.win_trades,
        "loss_trades": state.loss_trades,
        "ties": getattr(state, "ties", 0),
        "balance": round(balance, 2),
        "ref_balance": round(ref_balance, 2),
        "drawdown_threshold": round(drawdown_threshold, 2),
        "drawdown_pct": round(dd_pct, 1),
        "next_ref": round(next_ref, 2),
        "total_skips": state.total_skips,
        "total_pair_changes": state.total_pair_changes,
        "turnover": round(getattr(state, "turnover", 0.0), 2),
        "turnover_limit": round(float(getattr(state, "turnover_limit", 0.0) or 0.0), 2),
        # [turnover_ui_final]
        "wins_by_attempt": export_attempts,
        "max_trades": getattr(state, "max_trades", None),
        # [Arena.ai Agent / Метрики адаптивной лестницы]
        "current_series": state.total_series + 1,
        "series_step": getattr(state, "adaptive_series_trades", 0) + 1,
        "adaptive_step": getattr(state, "adaptive_step", 1),
        "adaptive_max_steps": max_steps,
        "adaptive_bet": getattr(state, "adaptive_bet", 1.0),
        "adaptive_series_pnl": getattr(state, "adaptive_series_pnl", 0.0),
        "adaptive_series_trades": getattr(state, "adaptive_series_trades", 0),
        "pairs": list(getattr(state, "pairs", [])),
    }

    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        import logging
        logging.getLogger(__name__).debug(f"save_hud_to_json: {e}")


def print_hud(state, balance: float, ref_balance: float,
              drawdown_threshold: float, next_ref: float,
              double_mode: bool = False):
    """RU: Вывод карточки в stdout. / EN: Output HUD card to standard output."""
    print()
    print(render_hud(state, balance, ref_balance,
                     drawdown_threshold, next_ref, double_mode))
    print()
