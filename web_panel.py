#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
web_panel.py: Веб-панель управления и мониторинга торгового бота PocketOption.
Web Dashboard and Management Panel for PocketOption Trading Bot & Manual Analyzer.

[Arena.ai Agent / Веб-панель v2.1]:
  - RU: 1. Интерактивный HUD с мгновенным парсингом логов (баланс, PnL, винрейт, ступень адаптива, счетчики рисков);
        2. Фиксация последней сделки в HUD (карточка с цветом WIN/LOSS/TIE, временем, парой, ставкой и профитом);
        3. Мониторинг статуса текущей серии (ОТКРЫТА / ЗАКРЫТА WIN / ЗАКРЫТА LOSS);
        4. Отдельный блок 'Последний сигнал' внизу дашборда;
        5. Индикатор зависания бота при hud_age_sec > 120 (предупреждение с кнопкой перезапуска);
        6. Цветной ANSI-лог в реальном времени (последние 100 строк);
        7. Редактор настроек config.json с валидацией и кнопкой "Перезапустить бота";
        8. Управление ручным анализатором analyzer_manual.py (--auto, --top, ручная пара) с живым логом;
        9. Автономный асинхронный сервер на базе aiohttp (0.0.0.0:8080).
"""
import argparse
import asyncio
import html
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional

from aiohttp import web

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "config.json"
CONFIG_BAK = BASE_DIR / "config.json.bak"
HUD_FILE = BASE_DIR / "hud.json"
HUD_MANUAL_FILE = BASE_DIR / "hud_manual.json"
MANUAL_ACTION_FILE = BASE_DIR / "manual_action.txt"
BOT_LOG_FILE = BASE_DIR / "analyzer_bot.log"
BOT_SCREEN_LOG = Path("/tmp/bot_screen.log")
MANUAL_LOG_FILE = BASE_DIR / "analyzer_manual.log"
MANUAL_SCREEN_LOG = Path("/tmp/manual_screen.log")
PAUSE_FLAG = BASE_DIR / "pause.flag"
STOP_FLAG = BASE_DIR / "stop.flag"

MSK = timedelta(hours=3)


def msk_now() -> datetime:
    """RU: Текущее время МСК (UTC+3). / EN: Current MSK timestamp (UTC+3)."""
    return datetime.now(timezone.utc) + MSK


# =====================================================================
# ANSI TO HTML COLOR CONVERTER
# RU: Конвертер ANSI escape-кодов в стилизованные HTML теги <span>.
# EN: High-fidelity ANSI escape code to styled HTML span converter.
# =====================================================================
ANSI_MAP = {
    '0': None,  # Reset
    '1': 'font-weight: bold;',
    '2': 'opacity: 0.75;',
    '3': 'font-style: italic;',
    '4': 'text-decoration: underline;',
    # Standard foreground
    '30': 'color: #6272a4;',
    '31': 'color: #ff5555;',
    '32': 'color: #50fa7b;',
    '33': 'color: #f1fa8c;',
    '34': 'color: #8be9fd;',
    '35': 'color: #ff79c6;',
    '36': 'color: #8be9fd;',
    '37': 'color: #f8f8f2;',
    # High-intensity foreground
    '90': 'color: #7982a9;',
    '91': 'color: #ff6e6e;',
    '92': 'color: #69ff94;',
    '93': 'color: #ffd866;',
    '94': 'color: #78dce8;',
    '95': 'color: #ff6188;',
    '96': 'color: #a9dc76;',
    '97': 'color: #ffffff;',
}


def ansi_to_html(raw_text: str) -> str:
    """RU: Преобразует текст с ANSI-кодами в безопасный цветной HTML."""
    escaped = html.escape(raw_text)
    pattern = re.compile(r'\x1b\[([0-9;]*)m')
    parts = []
    last_idx = 0
    open_spans = 0

    for match in pattern.finditer(escaped):
        start, end = match.span()
        parts.append(escaped[last_idx:start])
        last_idx = end

        codes = match.group(1).split(';') if match.group(1) else ['0']
        styles = []
        is_reset = False

        for code in codes:
            code = code.strip()
            if code == '0' or not code:
                is_reset = True
            elif code in ANSI_MAP and ANSI_MAP[code]:
                styles.append(ANSI_MAP[code])

        if is_reset and open_spans > 0:
            parts.append('</span>' * open_spans)
            open_spans = 0

        if styles:
            parts.append(f'<span style="{" ".join(styles)}">')
            open_spans += 1

    parts.append(escaped[last_idx:])
    if open_spans > 0:
        parts.append('</span>' * open_spans)

    return ''.join(parts)


def strip_ansi(raw_text: str) -> str:
    """RU: Очистка строки от всех ANSI escape-кодов."""
    return re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', raw_text)


# =====================================================================
# PROCESS UTILITIES
# RU: Проверка запущенных процессов бота и ручного анализатора.
# EN: Process inspection and management utilities.
# =====================================================================
def get_process_pid(process_pattern: str) -> Optional[int]:
    """RU: PID по /proc (без subprocess — быстро, не блокирует event loop)."""
    try:
        my_pid = os.getpid()
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            pid = int(name)
            if pid == my_pid:
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cmd = f.read().decode("utf-8", errors="ignore").replace("\x00", " ")
                if process_pattern in cmd:
                    return pid
            except Exception:
                continue
    except Exception:
        pass
    return None


def is_bot_running() -> bool:
    return get_process_pid("analyzer_bot.py") is not None


def is_manual_running() -> bool:
    return get_process_pid("analyzer_manual.py") is not None


def tail_lines(path: Path, max_bytes: int = 300_000, max_lines: int = 1500) -> List[str]:
    """RU: Читает последние max_lines строк из файла через бинарный seek (только хвост max_bytes)."""
    if not path.exists():
        return []
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes), os.SEEK_SET)
            if size > max_bytes:
                f.readline()
            data = f.read().decode("utf-8", errors="ignore")
        return data.splitlines()[-max_lines:]
    except Exception:
        return []


def read_file_tail(path: Path, max_lines: int = 100) -> List[str]:
    """RU: Чтение последних N строк файла через seek (быстро для больших логов)."""
    return tail_lines(path, max_bytes=300_000, max_lines=max_lines)



def save_json_safe(path: Path, data: dict) -> bool:
    try:
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        tmp.replace(path)
        return True
    except Exception:
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            return True
        except Exception:
            return False



def send_to_bot(stdin_text: str) -> bool:
    try:
        subprocess.run(["screen", "-S", "bot", "-p", "0", "-X", "stuff", stdin_text], capture_output=True, timeout=5)
        return True
    except Exception as e:
        print(f"send_to_bot error: {e}")
        return False


def read_screen_log(max_lines: int = 80) -> str:
    if BOT_SCREEN_LOG.exists():
        try:
            with open(BOT_SCREEN_LOG, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
            if lines:
                return "".join(lines[-max_lines:])
        except Exception:
            pass
    return ""


def load_json_safe(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# =====================================================================
# ADVANCED LOG TELEMETRY PARSER
# RU: Парсер логов для извлечения реального баланса, последней сделки,
#     статуса текущей серии и последнего сигнала.
# EN: High-performance log parser for real-time balance, last trade,
#     current series status, and latest signal extraction.
# =====================================================================
BALANCE_REGEX = re.compile(
    r'(?:💰\s*Баланс:?\s*\$?|Баланс(?:\s+до)?\s*=\s*\$?|Баланс:\s*\$?|→\s*\$?|Баланс\s*\$?)([0-9]+\.[0-9]{2})'
)




def _tail_lines(f, max_bytes: int = 300_000):
    """RU: Читает последние max_bytes файла и возвращает список строк (быстро для больших логов)."""
    try:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - max_bytes), os.SEEK_SET)
        if size > max_bytes:
            f.readline()
        data = f.read()
        if isinstance(data, bytes):
            data = data.decode("utf-8", errors="ignore")
        return data.splitlines()
    except Exception:
        return []

def parse_log_telemetry(log_path: Path, max_lines: int = 1500) -> Dict[str, Any]:
    """RU: Извлечение последней сделки, серии, сигналов и баланса из analyzer_bot.log."""
    res = {
        "balance": None,
        "last_trade": None,
        "series_num": 0,
        "series_status": "WAITING",
        "series_pnl": 0.0,
        "series_trades": 1,
        "last_signal_text": "🎯 Последний сигнал: нет данных",
    }
    if not log_path.exists():
        return res

    try:
        tail = tail_lines(log_path, max_bytes=1_000_000, max_lines=max_lines)
    except Exception:
        return res

    # 1. Извлечение последнего баланса (с конца лога)
    for l in reversed(tail):
        mb = BALANCE_REGEX.findall(l)
        if mb:
            try:
                v = float(mb[-1])
                if v > 0:
                    res["balance"] = v
                    break
            except ValueError:
                pass

    last_open = None
    last_open_idx = -1
    last_close = None
    last_close_idx = -1
    last_signal_data = None

    last_series_idx = -1
    last_series_num = 0
    last_series_step = 1
    last_series_pnl = 0.0

    for idx, line in enumerate(tail):
        # А. Сигналы сканера и анализатора
        m_sig = re.search(
            r"(\d{2}:\d{2}:\d{2}).*?(?:Найден\s+сигнал\s+на|Сигнал\s+подтвержден\s+на\s+текущей\s+паре)\s+([A-Za-z0-9_]+)\s*->\s*(CALL|PUT)\s*@\s*([0-9.]+)",
            line
        )
        if m_sig:
            t_str, p_str, sig_str, price_str = m_sig.groups()
            last_signal_data = {
                "time": t_str,
                "pair": p_str,
                "direction": sig_str,
                "price": price_str,
                "line_idx": idx
            }
        else:
            m_sig2 = re.search(r"(\d{2}:\d{2}:\d{2}).*?🎯\s*СИГНАЛ:\s*(CALL|PUT).*?@\s*([0-9.]+)", line)
            if m_sig2:
                t_str, sig_str, price_str = m_sig2.groups()
                prev_pair = last_signal_data["pair"] if last_signal_data else "UNKNOWN"
                last_signal_data = {
                    "time": t_str,
                    "pair": prev_pair,
                    "direction": sig_str,
                    "price": price_str,
                    "line_idx": idx
                }

        # Б. Открытие сделки
        m_open = re.search(
            r"(\d{2}:\d{2}:\d{2}).*?Открыл\s+\$([0-9.]+).*?\((CALL|PUT)\)\s+на\s+([A-Za-z0-9_]+)",
            line
        )
        if m_open:
            t_str, bet_str, sig_str, p_str = m_open.groups()
            payout = 92
            m_pay = re.search(r"payout\s+([0-9.]+)", line, re.IGNORECASE)
            if m_pay:
                try:
                    payout = int(float(m_pay.group(1)))
                except ValueError:
                    pass
            last_open = {
                "time": t_str,
                "amount": float(bet_str),
                "direction": sig_str,
                "pair": p_str,
                "payout": payout,
                "expiration": 60,
                "line_idx": idx
            }
            last_open_idx = idx

        # В. Закрытие сделки
        m_close = re.search(
            r"(\d{2}:\d{2}:\d{2}).*?Сделка\s+#\d+\s+закрыта:\s*.*?(WIN|LOSS|TIE).*?profit=([+-]?[0-9.]+)",
            line,
            re.IGNORECASE
        )
        if m_close:
            t_str, res_str, prof_str = m_close.groups()
            try:
                prof = round(float(prof_str), 2)
            except ValueError:
                prof = 0.0
            last_close = {
                "time": t_str,
                "result": res_str.upper(),
                "profit": prof,
                "line_idx": idx
            }
            last_close_idx = idx

        # Г. Старт или шаг серии (ищем последнее упоминание "Серия #N" в логе)
        m_s = re.search(r"Серия\s+#(\d+)", line)
        if m_s:
            last_series_idx = idx
            last_series_num = int(m_s.group(1))
            m_step_inline = re.search(r"Шаг\s+(\d+)", line)
            if m_step_inline:
                last_series_step = int(m_step_inline.group(1))
            m_pnl_inline = re.search(r"(?:Серия\s+)?PnL:\s*([+-]?)\s*\$?\s*([+-]?)\s*([0-9.]+)", line)
            if m_pnl_inline:
                s1, s2, num = m_pnl_inline.groups()
                sign = -1 if (s1 == '-' or s2 == '-') else 1
                last_series_pnl = sign * float(num)

    # 2. Формирование last_trade
    if last_close and last_open:
        if last_close_idx >= last_open_idx:
            res["last_trade"] = {
                "time": last_close["time"],
                "pair": last_open["pair"],
                "direction": last_open["direction"],
                "amount": last_open["amount"],
                "profit": last_close["profit"],
                "result": last_close["result"],
                "expiration": last_open.get("expiration", 60),
                "payout": last_open.get("payout", 92),
                "status": "closed"
            }
        else:
            res["last_trade"] = {
                "time": last_open["time"],
                "pair": last_open["pair"],
                "direction": last_open["direction"],
                "amount": last_open["amount"],
                "profit": 0.0,
                "result": "OPEN",
                "expiration": last_open.get("expiration", 60),
                "payout": last_open.get("payout", 92),
                "status": "open"
            }
    elif last_close:
        res["last_trade"] = {
            "time": last_close["time"],
            "pair": "—",
            "direction": "—",
            "amount": 0.0,
            "profit": last_close["profit"],
            "result": last_close["result"],
            "expiration": 60,
            "payout": 92,
            "status": "closed"
        }
    elif last_open:
        res["last_trade"] = {
            "time": last_open["time"],
            "pair": last_open["pair"],
            "direction": last_open["direction"],
            "amount": last_open["amount"],
            "profit": 0.0,
            "result": "OPEN",
            "expiration": last_open.get("expiration", 60),
            "payout": last_open.get("payout", 92),
            "status": "open"
        }

    # 3. Формирование статуса серии строго по ПОСЛЕДНЕЙ строке "Серия #N" из лога
    if last_series_idx != -1:
        res["series_num"] = last_series_num
        res["series_status"] = "OPEN"
        res["series_pnl"] = last_series_pnl
        res["series_trades"] = last_series_step

        for line in tail[last_series_idx:]:
            m_step = re.search(r"(?:Шаг|уровень|ДОГОН:\s*Шаг|стека:\s*\d+\s*→)\s*(\d+)", line)
            if m_step:
                res["series_trades"] = int(m_step.group(1))

            m_pnl = re.search(r"(?:Серия\s+)?PnL:\s*([+-]?)\s*\$?\s*([+-]?)\s*([0-9.]+)", line)
            if m_pnl:
                s1, s2, num = m_pnl.groups()
                sign = -1 if (s1 == '-' or s2 == '-') else 1
                res["series_pnl"] = sign * float(num)

            if "СЕРИЯ ВЫИГРАНА" in line:
                res["series_status"] = "CLOSED_WIN"
                m_win = re.search(r"Сделок:\s*(\d+).*?PnL:\s*([+-]?)\s*\$?\s*([+-]?)\s*([0-9.]+)", line)
                if m_win:
                    res["series_trades"] = int(m_win.group(1))
                    s1, s2, num = m_win.group(2), m_win.group(3), m_win.group(4)
                    sign = -1 if (s1 == '-' or s2 == '-') else 1
                    res["series_pnl"] = sign * float(num)
            elif "СЕРИЯ ПРОИГРАНА" in line or "СТЕК ПРЕВЫСИЛ" in line:
                res["series_status"] = "CLOSED_LOSS"
                m_loss = re.search(r"Сделок:\s*(\d+).*?(?:убытка|PnL):\s*([+-]?)\s*\$?\s*([+-]?)\s*([0-9.]+)", line)
                if m_loss:
                    res["series_trades"] = int(m_loss.group(1))
                    s1, s2, num = m_loss.group(2), m_loss.group(3), m_loss.group(4)
                    sign = -1 if (s1 == '-' or s2 == '-') else 1
                    res["series_pnl"] = -abs(sign * float(num))
    else:
        # В логе нет актуальной строки "Серия #" (вытеснена логами или сессия только запущена)
        res["series_num"] = None
        res["series_status"] = None
        res["series_pnl"] = 0.0
        res["series_trades"] = 1

    # 4. Формирование текста последнего сигнала
    if last_signal_data:
        s_dir = last_signal_data["direction"]
        s_pair = last_signal_data["pair"]
        s_price = last_signal_data["price"]
        dir_color = "#3fb950" if s_dir.upper() == "CALL" else "#f85149"
        pair_color = "#58a6ff"
        dir_span = f'<span style="color: {dir_color}; font-weight: 700;">{s_dir}</span>'
        pair_span = f'<span style="color: {pair_color}; font-weight: 700;">{s_pair}</span>'

        if last_open and abs(last_open["line_idx"] - last_signal_data["line_idx"]) <= 5:
            payout = last_open.get("payout", 92)
            op_time = last_open["time"]
            res["last_signal_text"] = (
                f"🎯 Последний сигнал: &nbsp; {dir_span} &nbsp;&nbsp; {pair_span} &nbsp;&nbsp; "
                f"@ {s_price}, экспирация 60 сек, payout {payout}%, {op_time}"
            )
        else:
            res["last_signal_text"] = (
                f"🎯 Последний сигнал: &nbsp; {dir_span} &nbsp;&nbsp; {pair_span} &nbsp;&nbsp; "
                f"@ {s_price} (экспирация 60 сек)"
            )
    elif last_open:
        o_dir = last_open["direction"]
        o_pair = last_open["pair"]
        o_payout = last_open.get("payout", 92)
        o_time = last_open["time"]
        dir_color = "#3fb950" if o_dir.upper() == "CALL" else "#f85149"
        pair_color = "#58a6ff"
        dir_span = f'<span style="color: {dir_color}; font-weight: 700;">{o_dir}</span>'
        pair_span = f'<span style="color: {pair_color}; font-weight: 700;">{o_pair}</span>'
        res["last_signal_text"] = (
            f"🎯 Последний сигнал: &nbsp; {dir_span} &nbsp;&nbsp; {pair_span} &nbsp;&nbsp; "
            f"экспирация 60 сек, payout {o_payout}%, {o_time}"
        )

    return res


# =====================================================================
# HUD & METRICS GENERATOR
# RU: Сбор полных метрик бота (hud.json + instant log telemetry + control state).
# EN: Aggregate full bot metrics combining hud.json, log telemetry & flags.
# =====================================================================
def get_combined_hud_data() -> Dict[str, Any]:
    hud = load_json_safe(HUD_FILE)
    cfg = load_json_safe(CONFIG_FILE)
    now = msk_now()

    work_on = bool(cfg.get("work_hours_enabled", False))
    work_h = cfg.get("work_hours", [])
    in_h = (now.hour in work_h) if work_on else True

    paused = PAUSE_FLAG.exists()
    stopped = STOP_FLAG.exists()
    bot_pid = get_process_pid("analyzer_bot.py")
    running = bot_pid is not None

    if stopped:
        state_str = "STOPPED"
        state_badge = "🛑 ОСТАНОВЛЕН (stop.flag)"
    elif not running:
        state_str = "NOT_RUNNING"
        state_badge = "❌ НЕ ЗАПУЩЕН"
    elif paused:
        state_str = "PAUSED"
        state_badge = "⏸ ПАУЗА (pause.flag)"
    elif not in_h:
        state_str = "OUT_OF_HOURS"
        state_badge = f"🌙 ВНЕ РАБОЧИХ ЧАСОВ ({now.hour}:00 МСК)"
    else:
        state_str = "WORKING"
        state_badge = "🟢 В РАБОТЕ"

    # Парсинг телеметрии из лога
    telemetry = parse_log_telemetry(BOT_LOG_FILE, max_lines=5000)
    log_balance = telemetry.get("balance")
    reported_balance = hud.get("balance", 0.0)
    active_balance = log_balance if log_balance is not None else reported_balance

    start_balance = hud.get("start_balance", cfg.get("min_balance_for_percent", 100.0))
    pnl = round(active_balance - start_balance, 2) if active_balance > 0 else hud.get("pnl", 0.0)
    pnl_pct = round((pnl / start_balance * 100.0), 2) if start_balance > 0 else 0.0

    hud_age_sec = int(time.time() - HUD_FILE.stat().st_mtime) if HUD_FILE.exists() else 999999

    # Задача 3: Статус серии (приоритет актуального состояния из hud.json с валидацией по логу)
    hud_series_num = int(hud.get("current_series") or (hud.get("total_series", 0) + 1))
    s_num_log = telemetry.get("series_num")
    if s_num_log and s_num_log >= hud_series_num:
        series_num = s_num_log
        series_status = telemetry.get("series_status", "OPEN")
        series_pnl = telemetry.get("series_pnl", 0.0)
        if series_pnl == 0.0 and hud.get("adaptive_series_pnl"):
            series_pnl = float(hud.get("adaptive_series_pnl"))
        series_trades = telemetry.get("series_trades", 1)
    else:
        series_num = hud_series_num
        is_active = (
            hud.get("adaptive_series_trades", 0) > 0
            or hud.get("adaptive_step", 1) > 1
            or hud.get("adaptive_series_pnl", 0.0) != 0.0
        )
        if is_active:
            series_status = "OPEN"
            series_pnl = float(hud.get("adaptive_series_pnl", 0.0))
            series_trades = int(hud.get("adaptive_step", 1))
        else:
            series_status = telemetry.get("series_status", "WAITING") if (s_num_log == hud_series_num) else "WAITING"
            series_pnl = float(hud.get("adaptive_series_pnl", 0.0))
            series_trades = int(hud.get("adaptive_series_trades", 0) or 1)

    # Задача 1: Расчет параметров карточки "Просадка и автостоп"
    ref_bal = float(hud.get("ref_balance") or start_balance or cfg.get("trading", {}).get("initial_balance", 80.0))
    drawdown_mode = str(cfg.get("drawdown_mode") or hud.get("drawdown_mode") or cfg.get("trading", {}).get("drawdown_mode", "usd"))
    drawdown_action = str(cfg.get("drawdown_action") or hud.get("drawdown_action") or cfg.get("trading", {}).get("drawdown_action", "stop"))

    try:
        from execution_engine import calc_drawdown_threshold
        _dd_lim, _dd_thresh, _dd_desc = calc_drawdown_threshold(ref_bal, active_balance)
    except Exception:
        _dd_thresh = float(hud.get("drawdown_threshold", 0.0))
        _dd_lim = 0.0
        _dd_desc = ""

    if _dd_thresh <= 0 and hud.get("drawdown_threshold"):
        _dd_thresh = float(hud.get("drawdown_threshold", 0.0))

    autostop_triggered_now = bool(active_balance > 0 and _dd_thresh > 0 and active_balance <= _dd_thresh) or STOP_FLAG.exists()
    autostop_threshold_str = f"${_dd_thresh:.2f}" if _dd_thresh > 0 else (hud.get("autostop_threshold_str") or f"${_dd_thresh:.2f}")
    cushion_usd = max(0.0, active_balance - _dd_thresh) if _dd_thresh > 0 else active_balance

    # Задача 2: Лимит сброса ставки
    reset_bet_limit = cfg.get("reset_bet_after_losses") if "reset_bet_after_losses" in cfg else cfg.get("trading", {}).get("reset_bet_after_losses", 0)

    return {
        "status": state_str,
        "status_badge": state_badge,
        "is_running": running,
        "is_paused": paused,
        "is_stopped": stopped,
        "bot_pid": bot_pid,
        "timestamp_msk": now.strftime("%Y-%m-%d %H:%M:%S"),
        "hud_age_sec": hud_age_sec,
        "balance": round(active_balance, 2),
        "balance_source": "log" if (log_balance is not None and log_balance != reported_balance) else "hud",
        "start_balance": round(start_balance, 2),
        "ref_balance": round(ref_bal, 2),
        "pnl": pnl,
        "pnl_pct": pnl_pct,
        "wr_series": hud.get("wr_series", 0.0),
        "wr_trades": hud.get("wr_trades", 0.0),
        "total_series": hud.get("total_series", 0),
        "total_wins": hud.get("total_wins", 0),
        "total_losses": hud.get("total_losses", 0),
        "total_trades": hud.get("total_trades", 0),
        "turnover": hud.get("turnover", 0.0),
        "turnover_limit": float(hud.get("turnover_limit", cfg.get("turnover_limit", 0.0)) or 0.0),
        # [turnover_ui_final]
        "win_trades": hud.get("win_trades", 0),
        "loss_trades": hud.get("loss_trades", 0),
        "ties": hud.get("ties", 0),
        "uptime_str": hud.get("uptime_str", "—"),
        "strategy_mode": hud.get("strategy_mode", cfg.get("strategy_mode", "FlipCore")),
        "adaptive_step": hud.get("adaptive_step", 1),
        "adaptive_max_steps": hud.get("adaptive_max_steps", cfg.get("adaptive_max_steps", 8)),
        "adaptive_bet": hud.get("adaptive_bet", 1.0),
        "adaptive_series_pnl": hud.get("adaptive_series_pnl", 0.0),
        "adaptive_series_trades": hud.get("adaptive_series_trades", 0),
        "global_consecutive_losses": hud.get("global_consecutive_losses", 0),
        "pair_consecutive_losses": hud.get("pair_consecutive_losses", 0),
        "max_consecutive_losses_limit": cfg.get("pause_after_consecutive_losses", 3),
        "reset_bet_after_losses_limit": reset_bet_limit,
        "pause_duration_minutes": cfg.get("pause_duration_minutes", 30),
        "wins_by_attempt": hud.get("wins_by_attempt", {}),
        "work_hours_enabled": work_on,
        "work_hours": work_h,
        "in_work_hours": in_h,
        "max_trades_count": cfg.get("max_trades_count", 50),
        "max_trades_enabled": cfg.get("max_trades_enabled", True),
        # Задача 1: Поля просадки и автостопа
        "drawdown_mode": drawdown_mode,
        "drawdown_action": drawdown_action,
        "drawdown_threshold": round(_dd_thresh, 2),
        "autostop_threshold_str": autostop_threshold_str,
        "autostop_triggered_now": autostop_triggered_now,
        "drawdown_cushion_usd": round(cushion_usd, 2),
        "max_drawdown_percent": cfg.get("max_drawdown_percent", 30),
        # Задачи 1, 2, 3:
        "last_trade": telemetry.get("last_trade"),
        "series_num": series_num,
        "series_status": series_status,
        "series_pnl": round(series_pnl, 2),
        "series_trades": series_trades,
        "last_signal": telemetry.get("last_signal_text"),
    }


# =====================================================================
# API REQUEST HANDLERS
# RU: Контроллеры REST API панели (HUD, логи, настройки, управление).
# EN: REST API request handlers for telemetry, logs, config & lifecycle.
# =====================================================================
async def handle_api_hud(request: web.Request) -> web.Response:
    """RU: Возвращает актуальные метрики бота с балансом, сделками и сигналами."""
    data = get_combined_hud_data()
    return web.json_response(data)


async def handle_api_logs(request: web.Request) -> web.Response:
    """RU: Возвращает логи с ANSI разметкой: полный вывод (html) и отфильтрованный хвост (hud_html)."""
    try:
        limit = int(request.query.get("lines", 100))
    except ValueError:
        limit = 100

    raw_lines = read_file_tail(BOT_LOG_FILE, limit)
    html_lines = [ansi_to_html(line.rstrip("\r\n")) for line in raw_lines]

    # Фильтр для компактного хвоста на главной странице HUD (убираем шум и спам):
    NOISE = (
        "PATCH_021:",
        "[CHECK_WIN]",
        "[Стратегия:",
        "update_trade_stats",
        "closed_deals пуст",
    )
    hud_lines = []
    for line in raw_lines:
        c = line.strip()
        if not c or c.endswith("[INFO]"):
            continue
        if any(n in line for n in NOISE):
            continue
        hud_lines.append(c)

    hud_html_lines = [ansi_to_html(line) for line in hud_lines[-25:] if line]

    return web.json_response({
        "file": str(BOT_LOG_FILE.name),
        "count": len(raw_lines),
        "html": "<br>\n".join(html_lines),         # 100% полный вывод для вкладки "Логи бота (Live)"
        "hud_html": "<br>".join(hud_html_lines),   # Отфильтрованный хвост без пустых строк (на каждой строке) для HUD
        "raw": "".join(raw_lines)
    })


async def handle_api_config_get(request: web.Request) -> web.Response:
    """RU: Чтение текущей конфигурации config.json."""
    cfg = load_json_safe(CONFIG_FILE)
    return web.json_response(cfg)


async def handle_api_config_post(request: web.Request) -> web.Response:
    """RU: Сохранение отредактированного config.json с валидацией и бэкапом."""
    try:
        new_data = await request.json()
        if not isinstance(new_data, dict):
            return web.json_response({"error": "Config must be a JSON object"}, status=400)

        # Создаем бэкап
        if CONFIG_FILE.exists():
            try:
                CONFIG_BAK.write_text(CONFIG_FILE.read_text(encoding="utf-8"), encoding="utf-8")
            except Exception:
                pass

        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(new_data, f, indent=2, ensure_ascii=False)

        return web.json_response({"success": True, "message": "Конфигурация успешно сохранена"})
    except json.JSONDecodeError as je:
        return web.json_response({"error": f"Невалидный JSON: {je}"}, status=400)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


async def handle_bot_control(request: web.Request) -> web.Response:
    """RU: Управление жизненным циклом бота (start, stop, pause, resume, restart)."""
    action = request.match_info.get("action", "").lower()
    py_exec = sys.executable

    if action == "pause":
        PAUSE_FLAG.touch()
        return web.json_response({"success": True, "message": "Пауза установлена (pause.flag)"})

    elif action == "resume":
        if PAUSE_FLAG.exists():
            PAUSE_FLAG.unlink()
        return web.json_response({"success": True, "message": "Пауза снята"})

    elif action == "stop":
        STOP_FLAG.touch()
        return web.json_response({"success": True, "message": "Флаг остановки stop.flag установлен"})

    elif action == "start":
        if is_bot_running():
            return web.json_response({"success": False, "message": "Бот уже запущен!"})
        if STOP_FLAG.exists():
            STOP_FLAG.unlink()

        screen_avail = subprocess.run(["which", "screen"], capture_output=True).returncode == 0
        if screen_avail:
            cmd = f"screen -dmS bot bash -c 'cd {BASE_DIR} && {py_exec} analyzer_bot.py; exec bash'"
            subprocess.run(cmd, shell=True)
        else:
            with open(BOT_LOG_FILE, "a", encoding="utf-8") as out:
                subprocess.Popen([py_exec, "analyzer_bot.py"], cwd=str(BASE_DIR),
                                 stdout=out, stderr=out, start_new_session=True)

        await asyncio.sleep(1.0)
        return web.json_response({"success": True, "message": "Бот успешно запущен", "pid": get_process_pid("analyzer_bot.py")})

    elif action == "restart":
        STOP_FLAG.touch()
        pid = get_process_pid("analyzer_bot.py")
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                pass
            await asyncio.sleep(1.5)
            if is_bot_running():
                try:
                    p = get_process_pid("analyzer_bot.py")
                    if p:
                        os.kill(p, signal.SIGKILL)
                except Exception:
                    pass

        if STOP_FLAG.exists():
            STOP_FLAG.unlink()
        if PAUSE_FLAG.exists():
            PAUSE_FLAG.unlink()

        screen_avail = subprocess.run(["which", "screen"], capture_output=True).returncode == 0
        if screen_avail:
            cmd = f"screen -dmS bot bash -c 'cd {BASE_DIR} && {py_exec} analyzer_bot.py; exec bash'"
            subprocess.run(cmd, shell=True)
        else:
            with open(BOT_LOG_FILE, "a", encoding="utf-8") as out:
                subprocess.Popen([py_exec, "analyzer_bot.py"], cwd=str(BASE_DIR),
                                 stdout=out, stderr=out, start_new_session=True)

        await asyncio.sleep(1.5)
        new_pid = get_process_pid("analyzer_bot.py")
        return web.json_response({"success": True, "message": "Бот перезапущен", "pid": new_pid})

    return web.json_response({"error": "Unknown action"}, status=400)


# =====================================================================
# MANUAL ANALYZER HANDLERS
# RU: Контроллеры для управления ручным анализатором analyzer_manual.py.
# EN: Controllers for interactive/automated analyzer_manual.py sessions.
# =====================================================================
async def handle_manual_status(request: web.Request) -> web.Response:
    """RU: Статус ручного анализатора и чтение hud_manual.json."""
    pid = get_process_pid("analyzer_manual.py")
    manual_hud = load_json_safe(HUD_MANUAL_FILE)
    if not isinstance(manual_hud, dict):
        manual_hud = {}

    # RU: Гарантируем заполнение стратегии даже при первичном запуске или перезаписи hud_manual.json
    strat = manual_hud.get("strategy")
    if not strat:
        title = str(manual_hud.get("title", ""))
        if "[" in title and "]" in title:
            strat = title.split("[", 1)[1].split("]", 1)[0].strip()

    if not strat or strat == "—":
        cfg = load_json_safe(CONFIG_FILE)
        strat = cfg.get("strategy_mode", cfg.get("strategy", "SR_CCI"))

    manual_hud["strategy"] = strat

    # RU: Информация о режиме мани-менеджмента
    if not manual_hud.get("bet_mode_label"):
        cfg = load_json_safe(CONFIG_FILE)
        bm = str(manual_hud.get("bet_mode") or cfg.get("bet_mode") or cfg.get("money_management_mode") or "").lower()
        if not bm:
            bm = "compensation" if cfg.get("adaptive_martingale", True) else "martingale"

        if bm in ("flat", "фикса", "fixed"):
            manual_hud["bet_mode"] = "flat"
            manual_hud["bet_mode_label"] = f"Фикса (${cfg.get('geometric_start_bet', 1.0):.2f})"
        elif bm in ("martingale", "мартингейл"):
            manual_hud["bet_mode"] = "martingale"
            manual_hud["bet_mode_label"] = f"Мартингейл (до {cfg.get('martingale_steps_count', 5)} ст., x{cfg.get('martingale_multiplier', 2.0):.2f})"
        else:
            manual_hud["bet_mode"] = "compensation"
            manual_hud["bet_mode_label"] = f"Догон на компенсацию (до {cfg.get('adaptive_max_steps', 13)} ст., x{cfg.get('adaptive_multiplier', 1.3):.2f})"

    # RU: Гарантируем поля сделок, винрейта и статуса для интерфейса
    ws = int(manual_hud.get("total_wins", 0))
    ls = int(manual_hud.get("total_losses", 0))
    ts = int(manual_hud.get("total_series", ws + ls))
    wt = int(manual_hud.get("win_trades", 0))
    lt = int(manual_hud.get("loss_trades", 0))
    sk = int(manual_hud.get("skips", 0))
    tt = int(manual_hud.get("total_trades", wt + lt))

    manual_hud["total_wins"] = ws
    manual_hud["total_losses"] = ls
    manual_hud["total_series"] = ts
    manual_hud["win_trades"] = wt
    manual_hud["loss_trades"] = lt
    manual_hud["skips"] = sk
    manual_hud["total_trades"] = tt

    if "wr_series" not in manual_hud or manual_hud.get("wr_series") is None:
        manual_hud["wr_series"] = round((ws / ts * 100.0), 1) if ts > 0 else 0.0
    if "wr_trades" not in manual_hud or manual_hud.get("wr_trades") is None:
        manual_hud["wr_trades"] = round((wt / tt * 100.0), 1) if tt > 0 else 0.0

    if "adaptive_series_pnl" in manual_hud and "series_pnl" not in manual_hud:
        manual_hud["series_pnl"] = manual_hud["adaptive_series_pnl"]
    elif "series_pnl" in manual_hud and "adaptive_series_pnl" not in manual_hud:
        manual_hud["adaptive_series_pnl"] = manual_hud["series_pnl"]

    if "adaptive_series_trades" in manual_hud and "series_trades" not in manual_hud:
        manual_hud["series_trades"] = manual_hud["adaptive_series_trades"]
    elif "series_trades" in manual_hud and "adaptive_series_trades" not in manual_hud:
        manual_hud["adaptive_series_trades"] = manual_hud["series_trades"]

    if "waiting_outcome" not in manual_hud:
        manual_hud["waiting_outcome"] = False
    if "last_deal_pair" not in manual_hud:
        manual_hud["last_deal_pair"] = ""
    if "last_deal_signal" not in manual_hud:
        manual_hud["last_deal_signal"] = ""
    if "last_deal_signal_text" not in manual_hud:
        manual_hud["last_deal_signal_text"] = ""
    if "last_deal_expiration" not in manual_hud:
        manual_hud["last_deal_expiration"] = 60

    return web.json_response({
        "is_running": pid is not None,
        "pid": pid,
        "hud": manual_hud
    })


async def handle_manual_action(request: web.Request) -> web.Response:
    """RU: Отправка действия (+, -, 0, q, r, n) в ручной анализатор."""
    try:
        body = await request.json()
    except Exception:
        body = {}

    action = str(body.get("action", "")).strip().lower()
    canonical = None
    label = ""

    if action in ("+", "w", "win", "плюс"):
        canonical = "+"
        label = "WIN (+)"
    elif action in ("-", "l", "loss", "минус"):
        canonical = "-"
        label = "LOSS (-)"
    elif action in ("0", "s", "skip", "пропуск", "возврат", "ничья"):
        canonical = "0"
        label = "Возврат / Пропуск (0)"
    elif action in ("q", "quit", "exit", "выход"):
        canonical = "q"
        label = "Выход (q)"
    elif action in ("r", "repeat", "повторить", "повтор"):
        canonical = "r"
        label = "Повторить (r)"
    elif action in ("n", "next", "другая", "другая пара", "след", "2"):
        canonical = "n"
        label = "Другая пара (n)"
    elif action == "1":
        # '1' в терминале может соответствовать WIN или 'Повторить (1)'
        canonical = "r" if body.get("context") == "choice" else "+"
        label = "Повторить (r)" if canonical == "r" else "WIN (+)"
    elif action == "2":
        canonical = "n"
        label = "Другая пара (n)"
    else:
        return web.json_response({"success": False, "message": f"Неизвестная команда: '{action}'"}, status=400)

    try:
        MANUAL_ACTION_FILE.write_text(canonical, encoding="utf-8")
        return web.json_response({
            "success": True,
            "action": canonical,
            "message": f"Команда {label} успешно отправлена"
        })
    except Exception as e:
        return web.json_response({"success": False, "message": f"Ошибка отправки команды: {e}"}, status=500)


async def handle_manual_start(request: web.Request) -> web.Response:
    """RU: Запуск analyzer_manual.py с аргументами (--auto, --top, pair)."""
    if is_manual_running():
        return web.json_response({"success": False, "message": "Ручной анализатор уже запущен"})

    try:
        body = await request.json()
    except Exception:
        body = {}

    mode = body.get("mode", "auto")
    pair = body.get("pair", "").strip()
    bet_mode = body.get("bet_mode")
    start_bet = body.get("start_bet")
    multiplier = body.get("multiplier")
    max_steps = body.get("max_steps")

    # Сохраняем выбранный режим мани-менеджмента в config.json перед запуском
    if bet_mode or start_bet is not None or multiplier is not None or max_steps is not None:
        cfg = load_json_safe(CONFIG_FILE)
        if bet_mode:
            cfg["bet_mode"] = bet_mode
            cfg["money_management_mode"] = bet_mode
            if bet_mode == "compensation":
                cfg["adaptive_martingale"] = True
            elif bet_mode in ("martingale", "flat"):
                cfg["adaptive_martingale"] = False
        if start_bet is not None:
            try:
                s_val = float(str(start_bet).replace(",", "."))
                cfg["geometric_start_bet"] = s_val
                cfg["fixed_bet"] = s_val
            except (ValueError, TypeError):
                pass
        if multiplier is not None:
            try:
                m_val = float(str(multiplier).replace(",", "."))
                if bet_mode == "martingale":
                    cfg["martingale_multiplier"] = m_val
                else:
                    cfg["adaptive_multiplier"] = m_val
            except (ValueError, TypeError):
                pass
        if max_steps is not None:
            try:
                step_val = int(str(max_steps).strip())
                if bet_mode == "martingale":
                    cfg["martingale_steps_count"] = step_val
                else:
                    cfg["adaptive_max_steps"] = step_val
            except (ValueError, TypeError):
                pass
        save_json_safe(CONFIG_FILE, cfg)

    py_exec = sys.executable

    # RU: Проверяем наличие venv (если есть activate - используем, если нет - прямой вызов)
    venv_act = None
    for cand in [BASE_DIR / "venv" / "bin" / "activate", BASE_DIR / ".venv" / "bin" / "activate"]:
        if cand.exists():
            venv_act = cand
            break
    act_cmd = f"source {venv_act} && " if venv_act else ""

    if mode == "auto":
        arg_str = "--auto"
    elif mode == "top":
        arg_str = f"--top {body.get('top_count', 5)}"
    elif mode == "pair" and pair:
        arg_str = pair
    else:
        arg_str = "--auto"

    # Сбрасываем старую screen-сессию manual (если screen установлен)
    if shutil.which("screen"):
        subprocess.run(["screen", "-X", "-S", "manual", "quit"], capture_output=True)
        subprocess.run(["screen", "-wipe"], capture_output=True)
    await asyncio.sleep(0.3)

    if MANUAL_SCREEN_LOG.exists():
        try:
            MANUAL_SCREEN_LOG.unlink()
        except Exception:
            pass

    screen_avail = shutil.which("screen") is not None
    if screen_avail:
        screen_cmd = (
            f"screen -dmS manual -L -Logfile {MANUAL_SCREEN_LOG} "
            f"bash -c 'cd {BASE_DIR} && {act_cmd}{py_exec} analyzer_manual.py {arg_str}; exec bash'"
        )
        subprocess.run(screen_cmd, shell=True)
    else:
        args = [py_exec, "analyzer_manual.py"] + arg_str.split()
        with open(MANUAL_LOG_FILE, "a", encoding="utf-8") as out:
            subprocess.Popen(args, cwd=str(BASE_DIR), stdout=out, stderr=out, start_new_session=True)

    await asyncio.sleep(2.0)
    pid = get_process_pid("analyzer_manual.py")
    if pid is not None:
        return web.json_response({
            "success": True,
            "message": f"Ручной анализатор запущен (PID: {pid})",
            "pid": pid
        })
    else:
        err_hint = ""
        if MANUAL_SCREEN_LOG.exists():
            try:
                raw_s = MANUAL_SCREEN_LOG.read_text(encoding="utf-8", errors="ignore").strip()
                if raw_s:
                    err_hint = raw_s.splitlines()[-1]
            except Exception:
                pass
        if not err_hint and MANUAL_LOG_FILE.exists():
            try:
                tail = read_file_tail(MANUAL_LOG_FILE, 3)
                if tail:
                    err_hint = tail[-1].strip()
            except Exception:
                pass

        msg = f"Не удалось запустить analyzer_manual.py: {err_hint}" if err_hint else "Не удалось запустить analyzer_manual.py. Проверьте PO_SSID / ~/.po_ssid"
        return web.json_response({"success": False, "message": msg, "pid": None})


async def handle_manual_stop(request: web.Request) -> web.Response:
    """RU: Остановка ручного анализатора + screen kill."""
    pid = get_process_pid("analyzer_manual.py")
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
            await asyncio.sleep(0.5)
            if is_manual_running():
                os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
    subprocess.run(["screen", "-X", "-S", "manual", "quit"], capture_output=True)
    subprocess.run(["screen", "-wipe"], capture_output=True)
    return web.json_response({"success": True, "message": "Ручной анализатор остановлен"})


async def handle_manual_key(request: web.Request) -> web.Response:
    """RU: Отправить клавишу в TTY ручного анализатора через screen stuff."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid json"}, status=400)
    key = str(data.get("key", ""))
    if not key:
        return web.json_response({"error": "empty key"}, status=400)
    try:
        subprocess.run(
            ["screen", "-S", "manual", "-p", "0", "-X", "stuff", key],
            capture_output=True, timeout=5
        )
        return web.json_response({"success": True, "sent": key})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


async def handle_manual_logs(request: web.Request) -> web.Response:
    """RU: Возвращает последние строки логов ручного анализатора (screen или файл)."""
    try:
        limit = int(request.query.get("lines", 100))
    except ValueError:
        limit = 100

    _src = MANUAL_SCREEN_LOG if (MANUAL_SCREEN_LOG.exists() and MANUAL_SCREEN_LOG.stat().st_size > 0) else MANUAL_LOG_FILE
    raw_lines = read_file_tail(_src, limit)
    html_lines = [ansi_to_html(line.rstrip("\r\n")) for line in raw_lines]
    return web.json_response({
        "file": str(_src.name),
        "count": len(raw_lines),
        "html": "<br>\n".join(html_lines)
    })


# =====================================================================
# EMBEDDED SINGLE-PAGE WEB INTERFACE (HTML + CSS + JAVASCRIPT)
# =====================================================================
INDEX_HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>PocketOption Analyzer Bot — Web Panel</title>
  <style>
    :root {
      --bg: #0d1117;
      --card-bg: #161b22;
      --border: #30363d;
      --accent-blue: #58a6ff;
      --accent-green: #3fb950;
      --accent-red: #f85149;
      --accent-yellow: #d29922;
      --accent-purple: #bc8cff;
      --text: #c9d1d9;
      --text-dim: #8b949e;
      --code-bg: #0b0e14;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      font-size: 14px;
      line-height: 1.5;
    }
    header {
      background: #090d13;
      border-bottom: 1px solid var(--border);
      padding: 12px 24px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      position: sticky;
      top: 0;
      z-index: 100;
    }
    .header-left { display: flex; align-items: center; gap: 14px; }
    .brand { font-size: 16px; font-weight: 700; color: #fff; display: flex; align-items: center; gap: 8px; }
    .status-badge {
      display: inline-flex;
      align-items: center;
      padding: 3px 10px;
      border-radius: 12px;
      font-size: 12px;
      font-weight: 600;
      background: #21262d;
      border: 1px solid var(--border);
    }
    .header-actions { display: flex; align-items: center; gap: 8px; }
    .btn {
      cursor: pointer;
      border: 1px solid var(--border);
      background: #21262d;
      color: #fff;
      padding: 6px 14px;
      border-radius: 6px;
      font-size: 13px;
      font-weight: 600;
      transition: all 0.15s ease;
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }
    .btn:hover { background: #30363d; }
    .btn-green { background: #238636; border-color: #2ea043; }
    .btn-green:hover { background: #2ea043; }
    .btn-red { background: #da3633; border-color: #f85149; }
    .btn-red:hover { background: #b62324; }
    .btn-yellow { background: #9e6a03; border-color: #bb8009; }
    .btn-yellow:hover { background: #bb8009; }
    .btn-blue { background: #1f6feb; border-color: #388bfd; }
    .btn-blue:hover { background: #388bfd; }

    /* Nav Tabs */
    nav.tabs {
      background: #0d1117;
      border-bottom: 1px solid var(--border);
      padding: 0 24px;
      display: flex;
      gap: 16px;
    }
    .tab-btn {
      background: none;
      border: none;
      border-bottom: 2px solid transparent;
      color: var(--text-dim);
      padding: 12px 6px;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
      transition: color 0.15s;
    }
    .tab-btn.active {
      color: #fff;
      border-bottom-color: var(--accent-blue);
    }

    main { padding: 24px; max-width: 1400px; margin: 0 auto; }
    .tab-content { display: none; }
    .tab-content.active { display: block; }

    /* Cards Grid */
    .grid-4 {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
      gap: 16px;
      margin-bottom: 20px;
    }
    .grid-3 {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
      gap: 16px;
      margin-bottom: 20px;
    }
    .grid-2 {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(400px, 1fr));
      gap: 16px;
      margin-bottom: 20px;
    }
    .card {
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 16px;
    }
    .card-title {
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.5px;
      color: var(--text-dim);
      margin-bottom: 8px;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .card-val {
      font-size: 22px;
      font-weight: 700;
      color: #fff;
    }
    .card-sub {
      font-size: 12px;
      color: var(--text-dim);
      margin-top: 4px;
    }
    .text-green { color: var(--accent-green) !important; }
    .text-red { color: var(--accent-red) !important; }
    .text-yellow { color: var(--accent-yellow) !important; }
    .text-blue { color: var(--accent-blue) !important; }
    .text-dim { color: var(--text-dim) !important; }

    /* Risk indicators */
    .risk-meter {
      display: flex;
      gap: 6px;
      margin-top: 8px;
    }
    .risk-dot {
      width: 20px;
      height: 20px;
      border-radius: 4px;
      background: #21262d;
      border: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 11px;
      font-weight: 700;
    }
    .risk-dot.filled { background: var(--accent-red); border-color: #f85149; color: #fff; }

    /* Log Viewer */
    .log-container {
      background: var(--code-bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 14px;
      height: 580px;
      overflow-y: auto;
      font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
      font-size: 12.5px;
      line-height: 1.45;
      white-space: pre-wrap;
      word-break: break-all;
    }
    .hud-log-container {
      background: var(--code-bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 6px 10px;
      height: 115px;
      max-height: 120px;
      overflow-y: auto;
      font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
      font-size: 11.5px;
      line-height: 1.35;
      white-space: pre-wrap;
      word-break: break-all;
    }
    .log-toolbar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 12px;
    }
    .log-filter { display: flex; gap: 8px; }

    /* Table */
    table { width: 100%; border-collapse: collapse; margin-top: 10px; }
    th, td {
      border: 1px solid var(--border);
      padding: 8px 12px;
      text-align: left;
      font-size: 13px;
    }
    th { background: #21262d; color: #fff; }

    /* Editor */
    textarea.json-editor {
      width: 100%;
      height: 480px;
      background: var(--code-bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      color: #79c0ff;
      font-family: monospace;
      font-size: 13px;
      padding: 14px;
      resize: vertical;
    }
    .form-group { margin-bottom: 14px; }
    .form-group label { display: block; font-weight: 600; margin-bottom: 4px; color: #fff; }
    .form-control {
      width: 100%;
      background: var(--code-bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 12px;
      color: #fff;
      font-size: 14px;
    }

    /* Compact Active Signal Floating Banner */
    .fixed-signal-banner {
      position: fixed;
      right: 16px;
      bottom: 16px;
      max-width: 360px;
      width: calc(100% - 32px);
      z-index: 50;
      border-radius: 8px;
      padding: 10px 14px;
      color: #ffffff;
      box-shadow: 0 6px 20px rgba(0, 0, 0, 0.6);
      display: none;
      transition: all 0.25s ease;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    }
    .fixed-signal-banner.call {
      background: #238636;
      border: 2px solid #3fb950;
      animation: signalPulseCall 1.8s infinite;
    }
    .fixed-signal-banner.put {
      background: #da3633;
      border: 2px solid #f85149;
      animation: signalPulsePut 1.8s infinite;
    }
    @keyframes signalPulseCall {
      0%, 100% {
        box-shadow: 0 0 0 0 rgba(63, 185, 80, 0.75), 0 6px 20px rgba(0, 0, 0, 0.6);
      }
      50% {
        box-shadow: 0 0 0 10px rgba(63, 185, 80, 0), 0 6px 24px rgba(0, 0, 0, 0.8);
      }
    }
    @keyframes signalPulsePut {
      0%, 100% {
        box-shadow: 0 0 0 0 rgba(248, 81, 73, 0.75), 0 6px 20px rgba(0, 0, 0, 0.6);
      }
      50% {
        box-shadow: 0 0 0 10px rgba(248, 81, 73, 0), 0 6px 24px rgba(0, 0, 0, 0.8);
      }
    }
    @media (max-width: 640px) {
      .fixed-signal-banner {
        right: 12px;
        bottom: 12px;
        left: 12px;
        width: auto;
        max-width: none;
      }
    }

    /* Toast Notification */
    #toast {
      position: fixed;
      bottom: 24px;
      right: 24px;
      background: #238636;
      color: #fff;
      padding: 12px 20px;
      border-radius: 6px;
      font-weight: 600;
      box-shadow: 0 4px 12px rgba(0,0,0,0.5);
      display: none;
      z-index: 1000;
    }
  </style>
</head>
<body>

<header>
  <div class="header-left">
    <div class="brand">🤖 PocketOption Bot Web Panel</div>
    <div id="bot-status-badge" class="status-badge">Загрузка...</div>
    <div id="msk-clock" style="color: var(--text-dim); font-size: 12px;"></div>
  </div>
  <div class="header-actions">
    <button class="btn btn-green" onclick="controlBot('start')">▶ Старт</button>
    <button class="btn btn-yellow" onclick="controlBot('pause')">⏸ Пауза</button>
    <button class="btn" onclick="controlBot('resume')">▶ Возобновить</button>
    <button class="btn btn-red" onclick="controlBot('stop')">⏹ Стоп</button>
    <button class="btn btn-blue" onclick="controlBot('restart')">🔄 Перезапуск бота</button>
  </div>
</header>

<nav class="tabs">
  <button class="tab-btn active" onclick="switchTab('hud')">📊 HUD Дашборд</button>
  <button class="tab-btn" onclick="switchTab('logs')">📜 Логи бота (Live)</button>
  <button class="tab-btn" onclick="switchTab('settings')">⚙️ Настройки (config.json)</button>
  <button class="tab-btn" onclick="switchTab('manual')">🎯 Ручной режим (Manual)</button>
  <button class="tab-btn" onclick="switchTab('botmenu')">🎮 Меню бота</button>
</nav>

<!-- Компактный плавающий баннер активного сигнала Pocket Option -->
<div id="fixed-signal-banner" class="fixed-signal-banner">
  <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom: 4px;">
    <span style="font-size: 10px; text-transform: uppercase; letter-spacing: 0.8px; font-weight: 800; opacity: 0.95;">
      🎯 СИГНАЛ POCKET OPTION
    </span>
    <span id="fsb-timer" style="font-size: 11px; font-weight: 800; background: rgba(0,0,0,0.35); padding: 1px 6px; border-radius: 4px;">
      ⏳ 60 сек
    </span>
  </div>
  <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:6px; margin: 4px 0;">
    <div id="fsb-pair" style="font-size: 18px; font-weight: 900; letter-spacing: 0.3px;">EURUSD_otc</div>
    <div id="fsb-dir" style="font-size: 16px; font-weight: 900;">🟢 ВВЕРХ (CALL)</div>
  </div>
  <div style="display:flex; justify-content:space-between; align-items:center; margin-top: 6px; font-size: 12px; border-top: 1px solid rgba(255,255,255,0.25); padding-top: 4px;">
    <span>⏱ Экспирация: <strong id="fsb-exp">60 сек</strong></span>
    <span>💵 Ставка: <strong id="fsb-bet">$1.00</strong></span>
  </div>
</div>

<main>
  <!-- TAB 1: HUD DASHBOARD -->
  <div id="tab-hud" class="tab-content active">

    <!-- Задача 4: Индикатор зависания бота -->
    <div id="hang-warning" style="display:none; background: #da363322; border: 1px solid #f85149; color: #ff7b72; padding: 12px 18px; border-radius: 8px; margin-bottom: 16px; font-size: 14px; font-weight: 600; justify-content: space-between; align-items: center;">
      <span>⚠️ Возможно, бот завис (PATCH_021 цикл). Нажмите Перезапуск.</span>
      <button class="btn btn-red" onclick="controlBot('restart')">🔄 Перезапуск бота</button>
    </div>

    <!-- Верхний блок карточек -->
    <div class="grid-4">
      <!-- 1. Баланс -->
      <div class="card">
        <div class="card-title">
          <span>Текущий Баланс</span>
          <span id="bal-source" style="font-size: 10px; padding: 2px 6px; border-radius: 4px; background: #21262d;">log</span>
        </div>
        <div id="val-balance" class="card-val" style="font-size: 26px;">$0.00</div>
        <div id="val-pnl" class="card-sub">PnL: +$0.00 (+0.0%)</div>
      </div>

      <!-- Задача 2: Статус текущей серии -->
      <div class="card">
        <div class="card-title">
          <span>Статус серии</span>
          <span id="series-badge" style="font-size: 10px; padding: 2px 6px; border-radius: 4px; background: #21262d;">Адаптив</span>
        </div>
        <div id="val-series-status" class="card-val" style="font-size: 16px; line-height: 1.35;">Серия #0 — Ожидание</div>
        <div id="val-series-sub" class="card-sub">Шаг: 1 / 8 | Сделок: 0</div>
      </div>

      <!-- Задача 1: Фиксация последней сделки -->
      <div class="card">
        <div class="card-title">
          <span>Последняя сделка</span>
          <span id="trade-status-tag" style="font-size: 10px; padding: 2px 6px; border-radius: 4px; background: #21262d;">—</span>
        </div>
        <div id="val-last-trade" class="card-val" style="font-size: 20px;">—</div>
        <div id="val-last-trade-sub" class="card-sub">Нет данных по сделкам</div>
      </div>

      <!-- Винрейт -->
      <div class="card">
        <div class="card-title">Винрейт (Серии / Сделки)</div>
        <div id="val-winrates" class="card-val text-green" style="font-size: 26px;">0.0% / 0.0%</div>
        <div id="val-counts" class="card-sub">Серий: 0 | Сделок: 0 (0W / 0L / 0T)</div>
      </div>
    </div>

    <div class="grid-3">
      <!-- 1. Risk Guards Card -->
      <div class="card">
        <div class="card-title">🛡️ Защитные счетчики рисков</div>
        <div style="margin-bottom: 12px;">
          <div style="display:flex; justify-content:space-between; margin-bottom:4px;">
            <span>Глобальные минусы подряд (пауза при <span id="lbl-max-losses">3</span>):</span>
            <strong id="risk-global-count">0 / 3</strong>
          </div>
          <div id="risk-meter-global" class="risk-meter"></div>
        </div>

        <div style="margin-bottom: 12px;">
          <div style="display:flex; justify-content:space-between; margin-bottom:4px;">
            <span>Минусы подряд на текущей паре (ротация при 2):</span>
            <strong id="risk-pair-count">0 / 2</strong>
          </div>
          <div id="risk-meter-pair" class="risk-meter">
            <div class="risk-dot">1</div>
            <div class="risk-dot">2</div>
          </div>
        </div>

        <div style="font-size: 12px; color: var(--text-dim); margin-top: 10px;">
          • Сброс ставки: <span id="lbl-reset-bet-info">отключён (ставка растёт по всей лестнице)</span><br>
          • Длительность глобальной паузы: 30 минут<br>
          • Блокировка плохой пары (bad_pairs): 10 минут
        </div>
      </div>

      <!-- 2. Drawdown & Autostop Card (Задача 1) -->
      <div class="card">
        <div class="card-title" style="display: flex; justify-content: space-between; align-items: center;">
          <span>🛑 Просадка и автостоп</span>
          <span id="badge-autostop" class="status-badge text-green" style="font-size: 10px; padding: 2px 8px;">В НОРМЕ</span>
        </div>
        <table>
          <tr>
            <td>Порог автостопа:</td>
            <td><strong id="val-autostop-thresh" class="text-red">—</strong></td>
          </tr>
          <tr>
            <td>Запас до стопа:</td>
            <td><strong id="val-drawdown-cushion" class="text-green">$0.00</strong></td>
          </tr>
          <tr>
            <td>Режим просадки:</td>
            <td><span id="val-drawdown-mode" class="text-blue">USD (риск серии + 30%)</span></td>
          </tr>
          <tr>
            <td>Действие при просадке:</td>
            <td><span id="val-drawdown-action">Остановка (STOP)</span></td>
          </tr>
          <tr>
            <td>Базовый уровень (Ref):</td>
            <td id="val-drawdown-ref">$0.00</td>
          </tr>
        </table>
      </div>

      <!-- 3. Reference & Capital Card -->
      <div class="card">
        <div class="card-title">📈 Стратегия & Капитал</div>
        <table>
          <tr>
            <td>Стратегия торговли:</td>
            <td><strong id="val-strategy" class="text-blue">FlipCore</strong></td>
          </tr>
          <tr>
            <td>Аптайм сессии:</td>
            <td id="val-uptime">—</td>
          </tr>
          <tr>
            <td>Стартовый баланс:</td>
            <td id="tbl-start-bal">$0.00</td>
          </tr>
          <tr>
            <td>Базовый уровень (Reference):</td>
            <td id="tbl-ref-bal">$0.00</td>
          </tr>
          <tr>
            <td>PID процесса бота:</td>
            <td id="tbl-bot-pid">—</td>
          </tr>
        </table>
      </div>
    </div>

    <!-- Wins by attempt distribution -->
    <div class="card">
      <div class="card-title">📊 Распределение побед по шагам лестницы (Wins by Attempt)</div>
      <div id="attempts-container" style="display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px;"></div>
    </div>

    <!-- Задача 3: Отдельный блок "Последний сигнал" внизу HUD -->
    <div id="val-last-signal" class="card" style="margin-top: 16px; font-size: 14px; font-weight: 600; background: #161b22; border-left: 4px solid var(--accent-blue); padding: 14px 18px;">
      🎯 Последний сигнал: загрузка...
    </div>

    <!-- Компактный живой лог на 3 строчки с фильтром -->
    <div class="card" style="margin-top: 12px; padding: 10px 14px;">
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
        <span style="font-weight: 700; font-size: 12px; color: #fff; display: flex; align-items: center; gap: 6px;">
          📜 Живой лог (последние события)
        </span>
        <div style="display: flex; align-items: center; gap: 8px;">
          <button class="btn" style="padding: 2px 8px; font-size: 11px;" onclick="fetchBotLogs()">🔄</button>
          <button id="autoscroll-btn-hud" class="btn btn-blue" style="padding: 2px 8px; font-size: 11px;" onclick="toggleAutoScroll()">Автоскролл: ВКЛ</button>
        </div>
      </div>
      <div id="hud-bot-logs-viewer" class="hud-log-container">Загрузка логов...</div>
    </div>
  </div>

  <!-- TAB 2: LIVE BOT LOGS -->
  <div id="tab-logs" class="tab-content">
    <div class="log-toolbar">
      <div class="log-filter">
        <button class="btn" onclick="fetchBotLogs()">🔄 Обновить логи</button>
        <button id="autoscroll-btn" class="btn btn-blue" onclick="toggleAutoScroll()">Автоскролл: ВКЛ</button>
      </div>
      <div>
        <span style="color: var(--text-dim); font-size: 12px;">Показаны последние 100 строк (ANSI HTML)</span>
      </div>
    </div>
    <div id="bot-logs-viewer" class="log-container">Загрузка логов...</div>
  </div>

  <!-- TAB 3: SETTINGS EDITOR -->
  <div id="tab-settings" class="tab-content">
    <div class="grid-2">
      <div class="card">
        <div class="card-title">Быстрые параметры риска и стратегии</div>
        <div class="form-group">
          <label>Стратегия торговли:</label>
          <select id="cfg-strategy" class="form-control">
            <option value="FlipCore">FlipCore (импульс + адаптив)</option>
            <option value="Classic">Classic (3 TF RSI + CCI + ATR)</option>
            <option value="SR_CCI">SR_CCI (уровни П/С + CCI)</option>
          </select>
        </div>
        <div class="form-group">
          <label>Режим ставок (Money Management):</label>
          <select id="cfg-bet-mode" class="form-control" onchange="onBetModeChange()">
            <option value="compensation">Догон на компенсацию (адаптивная лестница)</option>
            <option value="martingale">Мартингейл (умножение на коэффициент)</option>
            <option value="flat">Фикса (фиксированная ставка без догона)</option>
          </select>
        </div>
        <div class="form-group">
          <label id="lbl-cfg-start-bet">Базовая ставка ($):</label>
          <input id="cfg-start-bet" type="number" step="0.5" class="form-control" value="1.0">
        </div>
        <div id="grp-cfg-mult" class="form-group">
          <label id="lbl-cfg-mult">Коэффициент умножения шага:</label>
          <input id="cfg-mult" type="number" step="0.05" class="form-control" value="1.3">
        </div>
        <div id="grp-cfg-max-steps" class="form-group">
          <label id="lbl-cfg-max-steps">Максимум шагов в серии:</label>
          <input id="cfg-max-steps" type="number" class="form-control" value="13">
        </div>
        <div class="form-group">
          <label>Сброс ставки после минусов (0 = отключён):</label>
          <input id="cfg-reset-after" type="number" class="form-control" value="0">
        </div>
        <div class="form-group">
          <label>Глобальная пауза после N минусов подряд:</label>
          <input id="cfg-pause-losses" type="number" class="form-control" value="3">
        </div>
        <div class="form-group">
          <label>Длительность паузы (минут):</label>
          <input id="cfg-pause-min" type="number" class="form-control" value="30">
        </div>
        <div style="display: flex; gap: 8px; margin-top: 14px;">
          <button class="btn btn-green" onclick="saveQuickConfig()">💾 Сохранить параметры</button>
          <button class="btn btn-blue" onclick="saveQuickConfigAndRestart()">💾 Сохранить и перезапустить бота</button>
        </div>
      </div>

      <div class="card">
        <div class="card-title">Полный редактор config.json (JSON)</div>
        <textarea id="raw-json-editor" class="json-editor" spellcheck="false"></textarea>
        <div style="display: flex; justify-content: flex-end; gap: 8px; margin-top: 12px;">
          <button class="btn" onclick="loadConfig()">Откатить изменения</button>
          <button class="btn btn-green" onclick="saveRawConfig()">Сохранить JSON</button>
        </div>
      </div>
    </div>
  </div>

  <!-- TAB 4: MANUAL ANALYZER -->
  <div id="tab-manual" class="tab-content">
    <div class="grid-2">
      <div class="card">
        <div class="card-title">Управление analyzer_manual.py</div>
        <div style="margin-bottom: 12px;">
          <span id="manual-status-badge" class="status-badge">Не запущен</span>
        </div>
        <div class="form-group">
          <label>Режим запуска:</label>
          <select id="manual-mode-select" class="form-control" onchange="onManualModeChange()">
            <option value="auto">Цикличный автосканер всех пар (--auto)</option>
            <option value="top">Топ-5 пар по доходности и винрейту (--top 5)</option>
            <option value="pair">Конкретная валютная пара</option>
          </select>
        </div>
        <div id="manual-pair-group" class="form-group" style="display:none;">
          <label>Имя валютной пары (например EURUSD_otc):</label>
          <input id="manual-pair-input" type="text" class="form-control" placeholder="EURUSD_otc">
        </div>
        <div class="form-group">
          <label>Режим мани-менеджмента:</label>
          <select id="manual-bet-mode-select" class="form-control" onchange="onManualBetModeChange()">
            <option value="compensation">Догон на компенсацию (с шагом и коэф)</option>
            <option value="martingale">Мартингейл (с шагом и коэф)</option>
            <option value="flat">Фикса (фиксированная ставка)</option>
          </select>
        </div>
        <div style="display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 8px; margin-bottom: 10px;" id="manual-bet-params-grid">
          <div class="form-group" style="margin-bottom:0;">
            <label style="font-size: 11px;">Ставка ($):</label>
            <input id="manual-start-bet-input" type="number" step="0.5" class="form-control" value="1.0" style="padding: 4px 8px; font-size: 12px;">
          </div>
          <div class="form-group" id="manual-mult-group" style="margin-bottom:0;">
            <label style="font-size: 11px;">Коэффициент:</label>
            <input id="manual-mult-input" type="number" step="0.1" class="form-control" value="1.3" style="padding: 4px 8px; font-size: 12px;">
          </div>
          <div class="form-group" id="manual-steps-group" style="margin-bottom:0;">
            <label style="font-size: 11px;">Макс. шагов:</label>
            <input id="manual-steps-input" type="number" class="form-control" value="13" style="padding: 4px 8px; font-size: 12px;">
          </div>
        </div>
        <div style="display: flex; gap: 8px; margin-top: 14px;">
          <button class="btn btn-green" onclick="startManualAnalyzer()">▶ Запустить анализатор</button>
          <button class="btn btn-red" onclick="stopManualAnalyzer()">⏹ Остановить</button>
        </div>
      </div>

      <div class="card">
        <div class="card-title">Метрики ручной сессии (hud_manual.json)</div>
        <table>
          <tr>
            <td>Текущий шаг / ставка:</td>
            <td id="m-val-step">Шаг 1 ($1.00)</td>
          </tr>
          <tr>
            <td>Сделок в серии / PnL серии:</td>
            <td id="m-val-pnl">—</td>
          </tr>
          <tr>
            <td>Винрейт (серии):</td>
            <td><strong id="m-val-wr-series" style="color: #d29922;">0.0%</strong></td>
          </tr>
          <tr>
            <td>Винрейт (сделки):</td>
            <td><strong id="m-val-wr-trades" style="color: #d29922;">0.0%</strong></td>
          </tr>
          <tr>
            <td>Серий (W / L):</td>
            <td id="m-val-series-counts">0 (0W / 0L)</td>
          </tr>
          <tr>
            <td>Сделок (W / L / S):</td>
            <td id="m-val-trades-counts">0 (0W / 0L / 0S)</td>
          </tr>
          <tr>
            <td>Общий счет сделок:</td>
            <td id="m-val-counts">0W / 0L</td>
          </tr>
          <tr>
            <td>Стратегия ручного анализа:</td>
            <td id="m-val-strat">—</td>
          </tr>
          <tr>
            <td>Режим мани-менеджмента:</td>
            <td id="m-val-bet-mode">Догон на компенсацию</td>
          </tr>
        </table>
      </div>
    </div>

    <!-- Карточка ручного ввода результата сделки (+, -, возврат, пропуск, выход) -->
    <div class="card" style="margin-top: 16px; border: 1px solid #30363d; background: #161b22;">
      <div class="card-title" style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px;">
        <span style="display: flex; align-items: center; gap: 8px;">
          <span>🎮 Ввод результата сделки</span>
          <span id="manual-deal-indicator" class="status-badge" style="font-size: 11px; padding: 2px 8px; background: #21262d; color: var(--text-dim);">Готов к вводу</span>
        </span>
        <span style="font-size: 11px; color: var(--text-dim);">Дублирует ввод в терминале (+, -, 0, q)</span>
      </div>

      <div id="manual-deal-banner" style="display: none; background: #0d1117; border: 1px solid #388bfd; border-radius: 6px; padding: 10px 14px; margin-bottom: 12px; font-size: 13px;">
        <!-- Динамическая информация об активном сигнале: Пара, Направление, Экспирация, Ставка -->
      </div>

      <div style="display: flex; gap: 10px; flex-wrap: wrap;">
        <button class="btn btn-green" style="font-size: 14px; padding: 8px 20px; font-weight: 600;" onclick="sendManualAction('+')">
          ➕ WIN (+)
        </button>
        <button class="btn btn-red" style="font-size: 14px; padding: 8px 20px; font-weight: 600;" onclick="sendManualAction('-')">
          ➖ LOSS (-)
        </button>
        <button class="btn btn-yellow" style="font-size: 14px; padding: 8px 18px; font-weight: 600;" onclick="sendManualAction('0')">
          ⚪ Возврат (0)
        </button>
        <button class="btn" style="font-size: 14px; padding: 8px 18px; font-weight: 600; background: #21262d; border-color: #30363d;" onclick="sendManualAction('0')">
          ⏭ Пропуск (0)
        </button>
        <button class="btn btn-blue" style="font-size: 14px; padding: 8px 18px; font-weight: 600;" onclick="sendManualAction('r')">
          🔄 Повторить (r)
        </button>
        <button class="btn" style="font-size: 14px; padding: 8px 18px; font-weight: 600; background: #8957e522; border: 1px solid #bc8cff; color: #bc8cff;" onclick="sendManualAction('n')">
          🔀 Другая пара (n)
        </button>
        <button class="btn" style="font-size: 14px; padding: 8px 18px; font-weight: 600; background: #30363d; border-color: #484f58; color: #ff7b72;" onclick="sendManualAction('q')">
          ⏹ Выход (q)
        </button>
      </div>
    </div>

    <div class="card" style="margin-top: 16px;">
      <div class="card-title">
        <span>Терминал ручного анализатора (analyzer_manual.log)</span>
        <button class="btn" onclick="fetchManualLogs()">🔄 Обновить</button>
      </div>
      <div id="manual-logs-viewer" class="log-container" style="height: 400px;">Логи ручного анализатора отсутствуют.</div>
    </div>
  </div>
<div id="tab-botmenu" class="tab-content">
    <div class="card" style="margin-bottom:16px;">
      <div class="card-title">🎮 Интерактивное меню бота (stdin → analyzer_bot.py)</div>
      <p style="color: var(--text-dim); font-size: 13px; margin-bottom: 12px;">
        Кнопки эмулируют ввод в терминал бота. Если меню видно внизу — жмите Enter для старта.
      </p>
      <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px;">
        <button class="btn" onclick="botSend('1\\n')">[1] Стратегии</button>
        <button class="btn" onclick="botSend('2\\n')">[2] Мартингейл</button>
        <button class="btn" onclick="botSend('3\\n')">[3] Риск-менеджмент</button>
        <button class="btn" onclick="botSend('4\\n')">[4] Время</button>
        <button class="btn" onclick="botSend('5\\n')">[5] Пары</button>
        <button class="btn" onclick="botSend('6\\n')">[6] Новости</button>
        <button class="btn" onclick="botSend('7\\n')">[7] FlipCore</button>
      </div>
      <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px;">
        <button class="btn btn-green" onclick="botSend('\\n')">[Enter] ЗАПУСК ТОРГОВЛИ</button>
        <button class="btn btn-blue" onclick="botSend('r\\n')">[r] Сброс</button>
        <button class="btn btn-red" onclick="botSend('q\\n')">[q] Выход</button>
      </div>
      <div style="display:flex; gap:8px;">
        <input id="bot-custom-input" type="text" class="form-control" placeholder="Произвольная команда (например '1')" style="flex:1;">
        <button class="btn btn-blue" onclick="botSendCustom()">📤 Отправить</button>
      </div>
    </div>

    <div class="card">
      <div class="card-title">
        <span>Вывод бота (screen log)</span>
        <button class="btn" onclick="fetchBotScreen()">🔄 Обновить</button>
      </div>
      <div id="bot-screen-viewer" class="log-container" style="height:500px;">Загрузка...</div>
    </div>
  </div>
</main>

<div id="toast"></div>

<script>
  let activeTab = 'hud';
  let autoScroll = true;
  let fullConfigObj = {};

  function showToast(msg, isError = false) {
    const t = document.getElementById('toast');
    t.innerText = msg;
    t.style.background = isError ? '#da3633' : '#238636';
    t.style.display = 'block';
    setTimeout(() => { t.style.display = 'none'; }, 3500);
  }

  function switchTab(tab) {
    activeTab = tab;
    document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
    event.target.classList.add('active');
    document.getElementById('tab-' + tab).classList.add('active');

    if (tab === 'logs') fetchBotLogs();
    if (tab === 'settings') loadConfig();
    if (tab === 'manual') { fetchManualStatus(); fetchManualLogs(); }
    if (tab === 'botmenu') fetchBotScreen();
  }

  function toggleAutoScroll() {
    autoScroll = !autoScroll;
    ['autoscroll-btn', 'autoscroll-btn-hud'].forEach(id => {
      const btn = document.getElementById(id);
      if (btn) {
        btn.innerText = autoScroll ? 'Автоскролл: ВКЛ' : 'Автоскролл: ВЫКЛ';
        btn.className = autoScroll ? 'btn btn-blue' : 'btn';
      }
    });
  }

  // Poll HUD telemetry
  async function fetchHUD() {
    try {
      const res = await fetch('/api/hud');
      const d = await res.json();

      document.getElementById('bot-status-badge').innerText = d.status_badge;
      document.getElementById('msk-clock').innerText = d.timestamp_msk + ' МСК';

      // 1. Баланс и PnL
      document.getElementById('val-balance').innerText = '$' + d.balance.toFixed(2);
      document.getElementById('bal-source').innerText = d.balance_source === 'log' ? '⚡ log (realtime)' : 'hud.json';
      
      const pnlEl = document.getElementById('val-pnl');
      pnlEl.innerText = `PnL: ${d.pnl >= 0 ? '+' : ''}$${d.pnl.toFixed(2)} (${d.pnl_pct >= 0 ? '+' : ''}${d.pnl_pct.toFixed(1)}%)`;
      pnlEl.className = d.pnl >= 0 ? 'card-sub text-green' : 'card-sub text-red';

      // 2. Задача 2: Статус текущей серии
      const sVal = document.getElementById('val-series-status');
      const sSub = document.getElementById('val-series-sub');
      const sNum = d.series_num || d.total_series || 1;
      const sPnl = d.series_pnl || 0.0;
      const sSign = sPnl >= 0 ? '+' : '';
      const maxSteps = d.adaptive_max_steps || 8;

      if (d.series_status === 'CLOSED_WIN') {
        sVal.innerText = `Серия #${sNum} — ЗАКРЫТА WIN (${sSign}$${sPnl.toFixed(2)})`;
        sVal.className = 'card-val text-green';
        sSub.innerText = `Сделок: ${d.series_trades} | Стек сброшен на Шаг 1 ($${(d.adaptive_bet || 1.0).toFixed(2)})`;
      } else if (d.series_status === 'CLOSED_LOSS') {
        sVal.innerText = `Серия #${sNum} — ЗАКРЫТА LOSS (-$${Math.abs(sPnl).toFixed(2)})`;
        sVal.className = 'card-val text-red';
        sSub.innerText = `Сделок: ${d.series_trades} | Превышен лимит шагов`;
      } else if (d.series_status === 'OPEN') {
        sVal.innerText = `Серия #${sNum} — ОТКРЫТА (PnL ${sSign}$${sPnl.toFixed(2)}, шаг ${d.adaptive_step}/${maxSteps})`;
        sVal.className = 'card-val text-blue';
        sSub.innerText = `Ставка: $${d.adaptive_bet.toFixed(2)} | Сделок в серии: ${d.series_trades}`;
      } else {
        sVal.innerText = `Серия #${sNum} — Ожидание первого сигнала`;
        sVal.className = 'card-val text-blue';
        sSub.innerText = `Ставка: $${(d.adaptive_bet || 1.0).toFixed(2)} | Макс. шагов: ${maxSteps}`;
      }

      // 3. Задача 1: Фиксация последней сделки
      const lt = d.last_trade;
      const ltVal = document.getElementById('val-last-trade');
      const ltSub = document.getElementById('val-last-trade-sub');
      const ltTag = document.getElementById('trade-status-tag');

      if (lt) {
        if (lt.status === 'open') {
          ltTag.innerText = 'В РАБОТЕ';
          ltTag.style.background = '#1f6feb44';
          ltVal.innerText = `⏳ ${lt.direction} $${lt.amount.toFixed(2)}`;
          ltVal.className = 'card-val text-blue';
          ltSub.innerText = `${lt.pair} | Payout ${lt.payout}% (${lt.time})`;
        } else {
          const isWin = lt.result === 'WIN';
          const isLoss = lt.result === 'LOSS';
          const sign = lt.profit >= 0 ? '+' : '';
          ltTag.innerText = lt.result;
          ltTag.style.background = isWin ? '#23863644' : (isLoss ? '#da363344' : '#21262d');

          ltVal.innerText = `${isWin ? '✅ WIN' : (isLoss ? '❌ LOSS' : '🟡 TIE')} ${sign}$${lt.profit.toFixed(2)}`;
          ltVal.className = isWin ? 'card-val text-green' : (isLoss ? 'card-val text-red' : 'card-val text-dim');
          ltSub.innerText = `${lt.pair} | ${lt.direction} $${lt.amount.toFixed(2)} (${lt.time}, ${lt.payout}%)`;
        }
      } else {
        ltTag.innerText = '—';
        ltVal.innerText = '—';
        ltVal.className = 'card-val';
        ltSub.innerText = 'Нет данных по сделкам';
      }

      // 4. Винрейты и счетчики (сделок 50 выполнено 32)
      document.getElementById('val-winrates').innerText = `${d.wr_series.toFixed(1)}% / ${d.wr_trades.toFixed(1)}%`;
      const maxTr = d.max_trades_count || 50;
      const countStr = d.max_trades_enabled
        ? `Сделок: ${maxTr} | Выполнено: ${d.total_trades} (${d.win_trades}W / ${d.loss_trades}L / ${d.ties}T)`
        : `Серий: ${d.total_series} | Сделок: ${d.total_trades} (${d.win_trades}W / ${d.loss_trades}L / ${d.ties}T)`;
      const _turn = Number(d.turnover || 0);
      const _turnLim = Number(d.turnover_limit || 0);
      const _turnStr = _turnLim > 0
        ? ` | Оборот: $${_turn.toFixed(2)} / $${_turnLim.toFixed(2)}`
        : ` | Оборот: $${_turn.toFixed(2)}`;
      document.getElementById('val-counts').innerText = countStr + _turnStr;

      document.getElementById('val-strategy').innerText = d.strategy_mode;
      document.getElementById('val-uptime').innerText = d.uptime_str;

      // 5. Защитные счетчики рисков
      const maxLoss = d.max_consecutive_losses_limit || 3;
      document.getElementById('lbl-max-losses').innerText = maxLoss;
      const gLoss = d.global_consecutive_losses || 0;
      document.getElementById('risk-global-count').innerText = `${gLoss} / ${maxLoss}`;
      
      const gMeter = document.getElementById('risk-meter-global');
      gMeter.innerHTML = '';
      for (let i = 1; i <= maxLoss; i++) {
        const dot = document.createElement('div');
        dot.className = (i <= gLoss) ? 'risk-dot filled' : 'risk-dot';
        dot.innerText = i;
        gMeter.appendChild(dot);
      }

      const pLoss = d.pair_consecutive_losses || 0;
      document.getElementById('risk-pair-count').innerText = `${pLoss} / 2`;
      const pDots = document.getElementById('risk-meter-pair').children;
      for (let i = 0; i < pDots.length; i++) {
        if (i < pLoss) pDots[i].classList.add('filled');
        else pDots[i].classList.remove('filled');
      }

      // Задача 2: Динамический текст сброса ставки
      const resetLim = d.reset_bet_after_losses_limit || 0;
      const resetEl = document.getElementById('lbl-reset-bet-info');
      if (resetEl) {
        resetEl.innerText = resetLim === 0 
          ? 'отключён (ставка растёт по всей лестнице)' 
          : `при шаге > ${resetLim}`;
      }

      // Задача 1: Карточка "Просадка и автостоп"
      const ddThresh = d.autostop_threshold_str || (d.drawdown_threshold ? '$' + d.drawdown_threshold.toFixed(2) : '—');
      const threshEl = document.getElementById('val-autostop-thresh');
      if (threshEl) threshEl.innerText = ddThresh;

      const cushion = d.drawdown_cushion_usd || 0;
      const cushionEl = document.getElementById('val-drawdown-cushion');
      if (cushionEl) {
        cushionEl.innerText = '$' + cushion.toFixed(2);
        cushionEl.className = cushion > 0 ? 'text-green' : 'text-red';
      }

      const modeStr = (d.drawdown_mode || 'usd').toUpperCase();
      const modeEl = document.getElementById('val-drawdown-mode');
      if (modeEl) {
        modeEl.innerText = modeStr === 'USD' ? 'USD (риск серии + 30%)' : `${modeStr} (${d.max_drawdown_percent || 30}%)`;
      }

      const actionStr = (d.drawdown_action || 'stop').toUpperCase();
      const actionEl = document.getElementById('val-drawdown-action');
      if (actionEl) {
        actionEl.innerText = actionStr === 'STOP' ? 'Остановка (STOP)' : 'Пауза (PAUSE)';
      }

      const refEl = document.getElementById('val-drawdown-ref');
      if (refEl) {
        refEl.innerText = '$' + (d.ref_balance || d.start_balance || 0).toFixed(2);
      }

      const asBadge = document.getElementById('badge-autostop');
      if (asBadge) {
        if (d.autostop_triggered_now) {
          asBadge.innerText = 'СРАБОТАЛ (СТОП)';
          asBadge.className = 'status-badge text-red';
          asBadge.style.borderColor = 'var(--accent-red)';
        } else {
          asBadge.innerText = 'В НОРМЕ';
          asBadge.className = 'status-badge text-green';
          asBadge.style.borderColor = 'var(--accent-green)';
        }
      }

      // 6. Базовая таблица
      document.getElementById('tbl-start-bal').innerText = '$' + d.start_balance.toFixed(2);
      document.getElementById('tbl-ref-bal').innerText = '$' + d.ref_balance.toFixed(2);
      document.getElementById('tbl-bot-pid').innerText = d.bot_pid ? `${d.bot_pid} (жив)` : 'не запущен';

      // 7. Задача 3: Отдельный блок "Последний сигнал"
      const sigEl = document.getElementById('val-last-signal');
      if (d.last_signal) {
        sigEl.innerHTML = d.last_signal;
      }

      // 8. Задача 4: Индикатор зависания бота
      const hangEl = document.getElementById('hang-warning');
      if (d.is_running && d.hud_age_sec > 120) {
        hangEl.style.display = 'flex';
      } else {
        hangEl.style.display = 'none';
      }

      // 9. Распределение побед по шагам
      renderAttempts(d.wins_by_attempt || {}, maxSteps);
    } catch (e) {
      console.warn("HUD update error:", e);
    }
  }

  function renderAttempts(attempts, maxSteps = 8) {
    const cont = document.getElementById('attempts-container');
    cont.innerHTML = '';
    const stepsCount = Math.max(maxSteps, 8);
    for (let step = 1; step <= stepsCount; step++) {
      const cnt = attempts[step] || attempts[String(step)] || 0;
      const box = document.createElement('div');
      box.style.background = cnt > 0 ? '#1f6feb22' : '#21262d';
      box.style.border = cnt > 0 ? '1px solid #388bfd' : '1px solid var(--border)';
      box.style.padding = '6px 12px';
      box.style.borderRadius = '6px';
      box.style.textAlign = 'center';
      box.style.minWidth = '65px';
      box.innerHTML = `<div style="font-size:11px; color:var(--text-dim);">Шаг ${step}</div><strong style="color:${cnt > 0 ? '#58a6ff' : '#8b949e'}">${cnt}</strong>`;
      cont.appendChild(box);
    }
  }

  // Poll Bot Logs
  async function fetchBotLogs() {
    try {
      const res = await fetch('/api/logs?lines=100');
      const d = await res.json();

      // 1. Полный вывод для вкладки "Логи бота (Live)" (не трогаем!)
      const vTab = document.getElementById('bot-logs-viewer');
      if (vTab) {
        vTab.innerHTML = d.html || 'Логи пусты.';
        if (autoScroll) vTab.scrollTop = vTab.scrollHeight;
      }

      // 2. Отфильтрованный компактный хвост для главной страницы HUD (3 строчки)
      const vHud = document.getElementById('hud-bot-logs-viewer');
      if (vHud) {
        vHud.innerHTML = d.hud_html || d.html || 'Логи пусты.';
        if (autoScroll) vHud.scrollTop = vHud.scrollHeight;
      }
    } catch (e) {
      console.warn("Logs error:", e);
    }
  }

  // Bot Lifecycle actions
  async function controlBot(action) {
    if (action === 'restart' && !confirm('Перезапустить процесс торгового бота?')) return;
    if (action === 'stop' && !confirm('Остановить торгового бота?')) return;

    try {
      const res = await fetch(`/api/bot/${action}`, { method: 'POST' });
      const d = await res.json();
      if (d.success) {
        showToast(d.message);
        setTimeout(fetchHUD, 1000);
      } else {
        showToast(d.message || 'Ошибка выполнения команды', true);
      }
    } catch (e) {
      showToast('Ошибка сети: ' + e, true);
    }
  }

  // Config Management
  function onBetModeChange() {
    const bm = document.getElementById('cfg-bet-mode').value;
    const grpMult = document.getElementById('grp-cfg-mult');
    const grpSteps = document.getElementById('grp-cfg-max-steps');
    const lblBet = document.getElementById('lbl-cfg-start-bet');
    if (bm === 'flat') {
      if (grpMult) grpMult.style.display = 'none';
      if (grpSteps) grpSteps.style.display = 'none';
      if (lblBet) lblBet.innerText = 'Фиксированная ставка ($):';
    } else {
      if (grpMult) grpMult.style.display = 'block';
      if (grpSteps) grpSteps.style.display = 'block';
      if (lblBet) lblBet.innerText = 'Базовая ставка ($):';
    }
  }

  function onManualBetModeChange() {
    const bm = document.getElementById('manual-bet-mode-select').value;
    const multGrp = document.getElementById('manual-mult-group');
    const stepsGrp = document.getElementById('manual-steps-group');
    if (bm === 'flat') {
      if (multGrp) multGrp.style.display = 'none';
      if (stepsGrp) stepsGrp.style.display = 'none';
    } else if (bm === 'martingale') {
      if (multGrp) multGrp.style.display = 'block';
      if (stepsGrp) stepsGrp.style.display = 'block';
      document.getElementById('manual-mult-input').value = 2.0;
      document.getElementById('manual-steps-input').value = 5;
    } else {
      if (multGrp) multGrp.style.display = 'block';
      if (stepsGrp) stepsGrp.style.display = 'block';
      document.getElementById('manual-mult-input').value = 1.3;
      document.getElementById('manual-steps-input').value = 13;
    }
  }

  async function loadConfig() {
    try {
      const res = await fetch('/api/config');
      fullConfigObj = await res.json();
      document.getElementById('raw-json-editor').value = JSON.stringify(fullConfigObj, null, 2);

      // Populate quick fields
      document.getElementById('cfg-strategy').value = fullConfigObj.strategy_mode || 'FlipCore';
      let bm = String(fullConfigObj.bet_mode || fullConfigObj.money_management_mode || '').toLowerCase();
      if (!bm) {
        bm = fullConfigObj.adaptive_martingale ? 'compensation' : 'martingale';
      }
      document.getElementById('cfg-bet-mode').value = bm;
      document.getElementById('cfg-start-bet').value = fullConfigObj.geometric_start_bet || fullConfigObj.fixed_bet || 1.0;
      document.getElementById('cfg-mult').value = (bm === 'martingale') ? (fullConfigObj.martingale_multiplier || 2.0) : (fullConfigObj.adaptive_multiplier || 1.3);
      document.getElementById('cfg-max-steps').value = (bm === 'martingale') ? (fullConfigObj.martingale_steps_count || 5) : (fullConfigObj.adaptive_max_steps || 13);
      document.getElementById('cfg-reset-after').value = (fullConfigObj.reset_bet_after_losses !== undefined) ? fullConfigObj.reset_bet_after_losses : 0;
      document.getElementById('cfg-pause-losses').value = fullConfigObj.pause_after_consecutive_losses || 3;
      document.getElementById('cfg-pause-min').value = fullConfigObj.pause_duration_minutes || 30;
      onBetModeChange();
    } catch (e) {
      showToast('Ошибка загрузки конфигурации', true);
    }
  }

  async function saveRawConfig() {
    try {
      const text = document.getElementById('raw-json-editor').value;
      const parsed = JSON.parse(text);
      const res = await fetch('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(parsed)
      });
      const d = await res.json();
      if (d.success) {
        showToast('Конфигурация успешно сохранена!');
        fullConfigObj = parsed;
      } else {
        showToast(d.error || 'Ошибка сохранения', true);
      }
    } catch (e) {
      showToast('Синтаксическая ошибка JSON: ' + e.message, true);
    }
  }

  async function saveQuickConfig() {
    const bm = document.getElementById('cfg-bet-mode').value;
    fullConfigObj.bet_mode = bm;
    fullConfigObj.money_management_mode = bm;
    fullConfigObj.strategy_mode = document.getElementById('cfg-strategy').value;
    fullConfigObj.geometric_start_bet = parseFloat(document.getElementById('cfg-start-bet').value) || 1.0;
    fullConfigObj.fixed_bet = fullConfigObj.geometric_start_bet;

    if (bm === 'compensation') {
      fullConfigObj.adaptive_martingale = true;
      fullConfigObj.adaptive_multiplier = parseFloat(document.getElementById('cfg-mult').value) || 1.3;
      fullConfigObj.adaptive_max_steps = parseInt(document.getElementById('cfg-max-steps').value) || 13;
    } else if (bm === 'martingale') {
      fullConfigObj.adaptive_martingale = false;
      fullConfigObj.martingale_mode = 'geometric';
      fullConfigObj.martingale_multiplier = parseFloat(document.getElementById('cfg-mult').value) || 2.0;
      fullConfigObj.geometric_multiplier = fullConfigObj.martingale_multiplier;
      fullConfigObj.martingale_steps_count = parseInt(document.getElementById('cfg-max-steps').value) || 5;
      fullConfigObj.geometric_max_steps = fullConfigObj.martingale_steps_count;
    } else if (bm === 'flat') {
      fullConfigObj.adaptive_martingale = false;
      fullConfigObj.martingale_steps_count = 1;
      fullConfigObj.geometric_max_steps = 1;
    }

    fullConfigObj.reset_bet_after_losses = parseInt(document.getElementById('cfg-reset-after').value) || 0;
    fullConfigObj.pause_after_consecutive_losses = parseInt(document.getElementById('cfg-pause-losses').value) || 3;
    fullConfigObj.pause_duration_minutes = parseFloat(document.getElementById('cfg-pause-min').value) || 30;

    document.getElementById('raw-json-editor').value = JSON.stringify(fullConfigObj, null, 2);
    await saveRawConfig();
  }

  async function saveQuickConfigAndRestart() {
    await saveQuickConfig();
    await controlBot('restart');
  }

  // Manual Analyzer Actions
  function onManualModeChange() {
    const m = document.getElementById('manual-mode-select').value;
    document.getElementById('manual-pair-group').style.display = (m === 'pair') ? 'block' : 'none';
  }

  async function fetchManualStatus() {
    try {
      const res = await fetch('/api/manual/status');
      const d = await res.json();
      const badge = document.getElementById('manual-status-badge');
      if (d.is_running) {
        badge.innerText = `🟢 Запущен (PID: ${d.pid})`;
        badge.className = 'status-badge text-green';
      } else {
        badge.innerText = '❌ Не запущен';
        badge.className = 'status-badge';
      }

      if (d.hud) {
        const strat = d.hud.strategy || 'FlipCore';
        document.getElementById('m-val-strat').innerHTML = `<span style="background: rgba(56, 139, 253, 0.15); color: #58a6ff; font-weight: 600; padding: 2px 8px; border-radius: 4px; border: 1px solid rgba(56, 139, 253, 0.3);">${strat}</span>`;
        if (d.hud.bet_mode_label) {
          const mEl = document.getElementById('m-val-bet-mode');
          if (mEl) mEl.innerText = d.hud.bet_mode_label;
        }
        document.getElementById('m-val-step').innerText = `Шаг ${d.hud.adaptive_step || 1} ($${(d.hud.adaptive_bet || 1.0).toFixed(2)})`;

        // Сделок в серии / PnL серии
        const sTrades = d.hud.adaptive_series_trades !== undefined
          ? d.hud.adaptive_series_trades
          : (d.hud.series_trades !== undefined ? d.hud.series_trades : 0);

        const sPnl = (d.hud.adaptive_series_pnl !== undefined && d.hud.adaptive_series_pnl !== null)
          ? Number(d.hud.adaptive_series_pnl)
          : ((d.hud.series_pnl !== undefined && d.hud.series_pnl !== null) ? Number(d.hud.series_pnl) : null);

        const pnlEl = document.getElementById('m-val-pnl');
        if (pnlEl) {
          if (sPnl === null) {
            pnlEl.innerText = '—';
            pnlEl.style.color = 'var(--text-dim)';
            pnlEl.style.fontWeight = 'normal';
          } else {
            const pnlFormatted = sPnl > 0
              ? `+$${sPnl.toFixed(2)}`
              : (sPnl < 0 ? `-$${Math.abs(sPnl).toFixed(2)}` : `$0.00`);
            pnlEl.innerText = `${sTrades} / ${pnlFormatted}`;
            if (sPnl > 0) {
              pnlEl.style.color = '#3fb950';
              pnlEl.style.fontWeight = 'bold';
            } else if (sPnl < 0) {
              pnlEl.style.color = '#f85149';
              pnlEl.style.fontWeight = 'bold';
            } else {
              pnlEl.style.color = 'var(--text-dim)';
              pnlEl.style.fontWeight = 'normal';
            }
          }
        }

        document.getElementById('m-val-counts').innerText = `${d.hud.win_trades || 0}W / ${d.hud.loss_trades || 0}L`;

        // 1. Винрейты и счетчики ручной сессии
        const totalSeries = Number(d.hud.total_series || 0);
        const totalWins = Number(d.hud.total_wins || 0);
        const totalLosses = Number(d.hud.total_losses || 0);

        const winTrades = Number(d.hud.win_trades || 0);
        const lossTrades = Number(d.hud.loss_trades || 0);
        const skips = Number(d.hud.skips || 0);
        const totalTrades = Number(d.hud.total_trades || (winTrades + lossTrades));

        let wrSeries = (d.hud.wr_series !== undefined && d.hud.wr_series !== null)
          ? Number(d.hud.wr_series)
          : (totalSeries > 0 ? (totalWins / totalSeries * 100.0) : 0);
        let wrTrades = (d.hud.wr_trades !== undefined && d.hud.wr_trades !== null)
          ? Number(d.hud.wr_trades)
          : ((winTrades + lossTrades) > 0 ? (winTrades / (winTrades + lossTrades) * 100.0) : 0);

        function getWrColor(wr, count) {
          if (count === 0 || wr === 0 || Math.abs(wr - 50.0) < 0.05) return '#d29922';
          if (wr > 50.0) return '#3fb950';
          return '#f85149';
        }

        const elWrS = document.getElementById('m-val-wr-series');
        if (elWrS) {
          elWrS.innerText = `${wrSeries.toFixed(1)}%`;
          elWrS.style.color = getWrColor(wrSeries, totalSeries);
        }
        const elWrT = document.getElementById('m-val-wr-trades');
        if (elWrT) {
          elWrT.innerText = `${wrTrades.toFixed(1)}%`;
          elWrT.style.color = getWrColor(wrTrades, (winTrades + lossTrades));
        }
        const elSc = document.getElementById('m-val-series-counts');
        if (elSc) {
          elSc.innerText = `${totalSeries} (${totalWins}W / ${totalLosses}L)`;
        }
        const elTc = document.getElementById('m-val-trades-counts');
        if (elTc) {
          elTc.innerText = `${totalTrades} (${winTrades}W / ${lossTrades}L / ${skips}S)`;
        }

        // 2. Яркий баннер активного сигнала (fixed) и инлайн-баннер
        const indicator = document.getElementById('manual-deal-indicator');
        const banner = document.getElementById('manual-deal-banner');
        const fixedBanner = document.getElementById('fixed-signal-banner');

        if (d.hud.waiting_outcome && d.hud.last_deal_pair) {
          indicator.innerText = '⏳ Ожидание результата';
          indicator.className = 'status-badge text-yellow';
          const isCall = (d.hud.last_deal_signal || '').toUpperCase() === 'CALL';
          const dirHtml = isCall
            ? '<span style="color:#3fb950; font-weight:bold;">🟢 ВВЕРХ (CALL)</span>'
            : '<span style="color:#f85149; font-weight:bold;">🔴 ВНИЗ (PUT)</span>';

          banner.style.display = 'block';
          banner.innerHTML = `<div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">` +
            `<span>📍 Пара: <strong style="color:#58a6ff;">${d.hud.last_deal_pair}</strong></span>` +
            `<span>🎯 Сигнал: ${dirHtml}</span>` +
            `<span>⏱ Экспирация: <strong style="color:#e3b341;">${d.hud.last_deal_expiration || 60} сек</strong></span>` +
            `<span>💵 Ставка: <strong>$${(d.hud.adaptive_bet || 1.0).toFixed(2)}</strong></span>` +
            `</div>`;

          if (fixedBanner) {
            fixedBanner.className = 'fixed-signal-banner ' + (isCall ? 'call' : 'put');
            fixedBanner.style.display = 'block';

            document.getElementById('fsb-pair').innerText = d.hud.last_deal_pair;
            document.getElementById('fsb-dir').innerHTML = isCall ? '🟢 ВВЕРХ (CALL)' : '🔴 ВНИЗ (PUT)';
            document.getElementById('fsb-exp').innerText = `${d.hud.last_deal_expiration || 60} сек`;
            document.getElementById('fsb-bet').innerText = `$${(d.hud.adaptive_bet || 1.0).toFixed(2)}`;

            let rem = d.hud.countdown_sec;
            if (rem === undefined || rem === null) {
              if (d.hud.signal_ts) {
                const elapsed = Math.floor(Date.now() / 1000 - d.hud.signal_ts);
                rem = Math.max(0, (d.hud.last_deal_expiration || 60) - elapsed);
              } else {
                rem = d.hud.last_deal_expiration || 60;
              }
            }
            const timerEl = document.getElementById('fsb-timer');
            if (timerEl) {
              timerEl.innerText = rem > 0 ? `⏳ ${rem} сек` : '⏳ Ожидание результата';
            }
          }
        } else {
          indicator.innerText = 'Готов к вводу';
          indicator.className = 'status-badge';
          banner.style.display = 'none';
          if (fixedBanner) {
            fixedBanner.style.display = 'none';
          }
        }
      }
    } catch (e) {
      console.warn("Manual status error:", e);
    }
  }

  async function sendManualAction(action) {
    try {
      const res = await fetch('/api/manual/action', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: action })
      });
      const d = await res.json();
      if (d.success) {
        showToast(d.message || `Команда '${action}' отправлена`);
        setTimeout(fetchManualLogs, 400);
        setTimeout(fetchManualStatus, 400);
      } else {
        showToast(d.message || 'Ошибка отправки', true);
      }
    } catch (e) {
      showToast('Ошибка сети при отправке команды: ' + e, true);
    }
  }

  async function startManualAnalyzer() {
    const mode = document.getElementById('manual-mode-select').value;
    const pair = document.getElementById('manual-pair-input').value.trim();
    const bet_mode = document.getElementById('manual-bet-mode-select').value;
    const start_bet = parseFloat(document.getElementById('manual-start-bet-input').value) || 1.0;
    const multiplier = parseFloat(document.getElementById('manual-mult-input').value) || 1.3;
    const max_steps = parseInt(document.getElementById('manual-steps-input').value) || 13;

    try {
      const res = await fetch('/api/manual/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode, pair, bet_mode, start_bet, multiplier, max_steps })
      });
      const d = await res.json();
      showToast(d.message, !d.success);
      setTimeout(fetchManualStatus, 1000);
      setTimeout(fetchManualLogs, 1500);
    } catch (e) {
      showToast('Ошибка запуска: ' + e, true);
    }
  }

  async function stopManualAnalyzer() {
    try {
      const res = await fetch('/api/manual/stop', { method: 'POST' });
      const d = await res.json();
      showToast(d.message);
      setTimeout(fetchManualStatus, 1000);
    } catch (e) {
      showToast('Ошибка остановки: ' + e, true);
    }
  }

  async function fetchManualLogs() {
    try {
      const res = await fetch('/api/manual/logs?lines=100');
      const d = await res.json();
      const viewer = document.getElementById('manual-logs-viewer');
      viewer.innerHTML = d.html || 'Логи ручного анализатора отсутствуют.';
      viewer.scrollTop = viewer.scrollHeight;
    } catch (e) {
      console.warn("Manual logs error:", e);
    }
  }

  
  async function botSend(text) {
    try {
      const res = await fetch('/api/bot/send', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: text }) });
      const d = await res.json();
      if (d.success) {
        showToast('Отправлено: ' + text.replace('\\n', '⏎'));
        setTimeout(fetchBotScreen, 500);
      } else {
        showToast('Ошибка: ' + (d.error || 'unknown'), true);
      }
    } catch(e) { showToast('Ошибка: ' + e, true); }
  }

  async function botSendCustom() {
    const inp = document.getElementById('bot-custom-input');
    if (!inp.value) return;
    await botSend(inp.value + '\\n');
    inp.value = '';
  }

  async function fetchBotScreen() {
    try {
      const res = await fetch('/api/bot/screen');
      const d = await res.json();
      const el = document.getElementById('bot-screen-viewer');
      if (el) { el.innerHTML = d.html || 'Нет вывода.'; el.scrollTop = el.scrollHeight; }
    } catch(e) { console.warn('fetchBotScreen:', e); }
  }


  // Periodic Auto-refresh loop
  setInterval(() => {
    fetchHUD();
    fetchManualStatus();
    if (activeTab === 'hud' || activeTab === 'logs') fetchBotLogs();
    if (activeTab === 'manual') fetchManualLogs();
    if (activeTab === 'botmenu') fetchBotScreen();
  }, 1500);

  // Initial load
  fetchHUD();
  fetchBotLogs();
  loadConfig();
</script>
</body>
</html>
"""




async def handle_api_bot_screen(request: web.Request) -> web.Response:
    text = read_screen_log(80)
    return web.json_response({"text": text, "html": ansi_to_html(text)})


async def handle_api_bot_send(request: web.Request) -> web.Response:
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid json"}, status=400)
    text_in = str(data.get("text", ""))
    if not text_in:
        return web.json_response({"error": "empty text"}, status=400)
    ok = send_to_bot(text_in)
    return web.json_response({"success": ok, "sent": text_in})


async def handle_index(request: web.Request) -> web.Response:
    """RU: Возвращает HTML-страницу веб-панели."""
    return web.Response(text=INDEX_HTML, content_type="text/html", charset="utf-8")


def make_app() -> web.Application:
    """RU: Фабрика aiohttp веб-приложения с зарегистрированными маршрутами."""
    app = web.Application()
    # Web UI
    app.router.add_get("/", handle_index)
    # HUD & Telemetry
    app.router.add_get("/hud", handle_api_hud)
    app.router.add_get("/api/hud", handle_api_hud)
    app.router.add_get("/api/status", handle_api_hud)
    # Logs
    app.router.add_get("/api/logs", handle_api_logs)
    # Config management
    app.router.add_get("/api/config", handle_api_config_get)
    app.router.add_post("/api/config", handle_api_config_post)
    # Bot lifecycle control
    app.router.add_post("/api/bot/{action}", handle_bot_control)
    app.router.add_get("/api/bot/screen", handle_api_bot_screen)
    app.router.add_post("/api/bot/send", handle_api_bot_send)
    # Manual analyzer control
    app.router.add_get("/api/manual/status", handle_manual_status)
    app.router.add_post("/api/manual/start", handle_manual_start)
    app.router.add_post("/api/manual/stop", handle_manual_stop)
    app.router.add_get("/api/manual/logs", handle_manual_logs)
    app.router.add_post("/api/manual/key", handle_manual_key)
    app.router.add_post("/api/manual/action", handle_manual_action)
    return app


def main():
    parser = argparse.ArgumentParser(description="PocketOption Web Panel")
    parser.add_argument("--host", default="0.0.0.0", help="Host to bind (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8080, help="Port to listen (default: 8080)")
    args = parser.parse_args()

    port = int(os.environ.get("PORT", args.port))
    app = make_app()
    print(f"🚀 Веб-панель запущена: http://{args.host}:{port}")
    web.run_app(app, host=args.host, port=port, print=print)


if __name__ == "__main__":
    main()
