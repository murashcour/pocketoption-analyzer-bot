#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
web_panel.py: Веб-панель управления и мониторинга торгового бота PocketOption.
Web Dashboard and Management Panel for PocketOption Trading Bot & Manual Analyzer.

[Arena.ai Agent / Веб-панель v2.0]:
  - RU: 1. Интерактивный HUD с мгновенным парсингом логов (баланс, PnL, винрейт, ступень адаптива, счетчики рисков);
        2. Цветной ANSI-лог в реальном времени (последние 100 строк) без мусорных кодов;
        3. Редактор настроек config.json с валидацией и кнопкой "Перезапустить бота";
        4. Управление ручным анализатором analyzer_manual.py (--auto, --top, ручная пара) с живым логом;
        5. Автономный асинхронный сервер на базе aiohttp (0.0.0.0:8080).
  - EN: 1. Interactive HUD with instant log regex parsing (balance, PnL, winrate, ladder step, risk guards);
        2. Clean real-time ANSI-colorized log viewer (last 100 lines);
        3. Config editor (config.json) with validation and "Restart bot" trigger;
        4. Manual analyzer controller (analyzer_manual.py: auto, top, pair) with live log streaming;
        5. Self-contained async server on aiohttp (0.0.0.0:8080).
"""
import argparse
import asyncio
import html
import json
import os
import re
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
BOT_LOG_FILE = BASE_DIR / "analyzer_bot.log"
MANUAL_LOG_FILE = BASE_DIR / "analyzer_manual.log"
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
    """RU: Возвращает PID процесса по шаблону или None."""
    try:
        res = subprocess.run(["pgrep", "-f", process_pattern],
                             capture_output=True, text=True, timeout=3)
        pids = [int(p) for p in res.stdout.strip().split() if p.isdigit()]
        my_pid = os.getpid()
        filtered = [p for p in pids if p != my_pid]
        return filtered[0] if filtered else None
    except Exception:
        return None


def is_bot_running() -> bool:
    return get_process_pid("analyzer_bot.py") is not None


def is_manual_running() -> bool:
    return get_process_pid("analyzer_manual.py") is not None


# =====================================================================
# INSTANT LOG PARSER FOR REAL-TIME BALANCE
# RU: Регулярное выражение и парсер последних строк лога для мгновенного баланса.
# EN: Regex and backwards tail parser for zero-delay balance extraction.
# =====================================================================
BALANCE_REGEX = re.compile(
    r'(?:💰\s*Баланс:?\s*\$?|Баланс(?:\s+до)?\s*=\s*\$?|Баланс:\s*\$?|→\s*\$?|Баланс\s*\$?)([0-9]+\.[0-9]{2})'
)


def extract_latest_balance_from_log(limit_lines: int = 200) -> Optional[float]:
    """RU: Быстрый поиск самого последнего значения баланса в analyzer_bot.log."""
    if not BOT_LOG_FILE.exists():
        return None
    try:
        with open(BOT_LOG_FILE, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        for line in reversed(lines[-limit_lines:]):
            matches = BALANCE_REGEX.findall(line)
            if matches:
                try:
                    val = float(matches[-1])
                    if val > 0:
                        return val
                except ValueError:
                    continue
    except Exception:
        pass
    return None


def read_file_tail(path: Path, max_lines: int = 100) -> List[str]:
    """RU: Чтение последних N строк файла."""
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        return lines[-max_lines:]
    except Exception:
        return []


def load_json_safe(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# =====================================================================
# HUD & METRICS GENERATOR
# RU: Сбор полных метрик бота (hud.json + instant log balance + control state).
# EN: Aggregate full bot metrics combining hud.json, log regex balance & flags.
# =====================================================================

def parse_manual_signal_from_log(max_lines: int = 400) -> Optional[dict]:
    """Парсит последний сигнал из analyzer_manual.log (пара, CALL/PUT, цена, payout, WR/EV)."""
    lines = read_file_tail(MANUAL_LOG_FILE, max_lines)
    if not lines:
        return None
    text = "".join(lines)

    matches = list(re.finditer(r'([A-Z0-9]+/[A-Z0-9]+_otc)\s*\(Payout:\s*(\d+)%\)', text))
    if not matches:
        return None

    last = matches[-1]
    block = text[last.start(): last.start() + 2000]
    pair = last.group(1)
    payout = int(last.group(2))

    dir_m = re.search(r'\b(CALL|PUT)\b', block)
    price_m = re.search(r'\b(\d+\.\d{4,6})\b', block)
    wr_m = re.search(r'WR\s*([\d.]+)%\s*\|\s*EV\s*([+-]?[\d.]+)%', block)

    return {
        "pair": pair,
        "payout": payout,
        "direction": dir_m.group(1) if dir_m else None,
        "price": price_m.group(1) if price_m else None,
        "wr": wr_m.group(1) if wr_m else None,
        "ev": wr_m.group(2) if wr_m else None,
    }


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

    # Instant balance from analyzer_bot.log
    log_balance = extract_latest_balance_from_log(200)
    
    # [Arena Patch] Проверка устаревания данных
    hud_age_sec = 0
    if HUD_FILE.exists():
        hud_age_sec = int(time.time() - HUD_FILE.stat().st_mtime)
    reported_balance = hud.get("balance", 0.0)
    # Приоритет: свежий hud.json (обновляется ботом каждые ~5 сек) → fallback на лог
    hud_fresh = (hud_age_sec is not None and hud_age_sec <= 60)
    if hud_fresh and reported_balance and reported_balance > 0:
        active_balance = reported_balance
    elif log_balance is not None:
        active_balance = log_balance
    else:
        active_balance = reported_balance

    start_balance = hud.get("start_balance", cfg.get("min_balance_for_percent", 100.0))
    pnl = round(active_balance - start_balance, 2) if active_balance > 0 else hud.get("pnl", 0.0)
    pnl_pct = round((pnl / start_balance * 100.0), 2) if start_balance > 0 else 0.0

    # --- Autostop calculation ---
    ref_balance = hud.get("ref_balance", start_balance)
    dd_mode = cfg.get("drawdown_mode", "percent")
    if dd_mode == "percent":
        dd_pct = float(cfg.get("max_drawdown_percent", 30))
        dd_threshold = ref_balance * (1 - dd_pct / 100.0)
        dd_str = f"{dd_threshold:.2f}$ ({dd_pct}% от {ref_balance:.2f}$)"
    else:
        start_bet = float(cfg.get("geometric_start_bet", 1.0))
        mult = float(cfg.get("adaptive_multiplier", 1.3))
        steps = int(cfg.get("adaptive_max_steps", 13))
        total_risk = sum(round(start_bet * (mult ** i), 2) for i in range(steps))
        buffer_pct = float(cfg.get("drawdown_buffer_percent", 30))
        limit = total_risk * (1 + buffer_pct / 100.0)
        dd_threshold = max(0.0, ref_balance - limit)
        dd_str = f"{dd_threshold:.2f}$ (риск {total_risk:.2f}$ + {buffer_pct}%)"
    dd_triggered = active_balance <= dd_threshold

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
        "balance_source": "hud" if (hud_age_sec is not None and hud_age_sec <= 60 and reported_balance and reported_balance > 0) else ("log" if log_balance is not None else "hud"),
        "start_balance": round(start_balance, 2),
        "ref_balance": hud.get("ref_balance") or start_balance,
        "pnl": pnl,
        "pnl_pct": pnl_pct,
        "wr_series": hud.get("wr_series", 0.0),
        "wr_trades": hud.get("wr_trades", 0.0),
        "total_series": hud.get("total_series", 0),
        "total_wins": hud.get("total_wins", 0),
        "total_losses": hud.get("total_losses", 0),
        "total_trades": hud.get("total_trades", 0),
        "win_trades": hud.get("win_trades", 0),
        "loss_trades": hud.get("loss_trades", 0),
        "ties": hud.get("ties", 0),
        "uptime_str": hud.get("uptime_str", "—"),
        "strategy_mode": hud.get("strategy_mode", cfg.get("strategy_mode", "FlipCore")),
        "adaptive_step": hud.get("adaptive_step", 1),
        "adaptive_max_steps": hud.get("adaptive_max_steps", cfg.get("adaptive_max_steps", 13)),
        "adaptive_bet": hud.get("adaptive_bet", 1.0),
        "adaptive_series_pnl": hud.get("adaptive_series_pnl", 0.0),
        "adaptive_series_trades": hud.get("adaptive_series_trades", 0),
        "global_consecutive_losses": hud.get("global_consecutive_losses", 0),
        "pair_consecutive_losses": hud.get("pair_consecutive_losses", 0),
        "max_consecutive_losses_limit": cfg.get("pause_after_consecutive_losses", 4),
        "reset_bet_after_losses_limit": cfg.get("reset_bet_after_losses", 6),
        "pause_duration_minutes": cfg.get("pause_duration_minutes", 30),
        "wins_by_attempt": hud.get("wins_by_attempt", {}),
        "drawdown_mode": dd_mode,
        "autostop_threshold_str": dd_str,
        "autostop_triggered_now": dd_triggered,
        "work_hours_enabled": work_on,
        "work_hours": work_h,
        "in_work_hours": in_h,
    }


# =====================================================================
# API REQUEST HANDLERS
# RU: Контроллеры REST API панели (HUD, логи, настройки, управление).
# EN: REST API request handlers for telemetry, logs, config & lifecycle.
# =====================================================================
async def handle_api_hud(request: web.Request) -> web.Response:
    """RU: Возвращает актуальные метрики бота с балансом из логов."""
    data = get_combined_hud_data()
    return web.json_response(data)


async def handle_api_logs(request: web.Request) -> web.Response:
    """RU: Возвращает последние 100 строк логов с ANSI разметкой."""
    try:
        limit = int(request.query.get("lines", 100))
    except ValueError:
        limit = 100

    raw_lines = read_file_tail(BOT_LOG_FILE, limit)
    html_lines = [ansi_to_html(line.rstrip("\r\n")) for line in raw_lines]
    return web.json_response({
        "file": str(BOT_LOG_FILE.name),
        "count": len(raw_lines),
        "html": "<br>\n".join(html_lines),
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
            except Exception as be:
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

        # Запуск в screen если доступен, иначе фоновым subprocess
        screen_avail = subprocess.run(["which", "screen"], capture_output=True).returncode == 0
        if screen_avail:
            cmd = f"screen -dmS bot bash -c 'cd {BASE_DIR} && {py_exec} analyzer_bot.py; exec bash'"
            subprocess.run(cmd, shell=True)
            await asyncio.sleep(12)
            subprocess.run("screen -S bot -p 0 -X stuff $'\\n'", shell=True)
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
            # Принудительный kill если процесс еще жив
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
            await asyncio.sleep(12)
            subprocess.run("screen -S bot -p 0 -X stuff $'\\n'", shell=True)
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
    return web.json_response({
        "is_running": pid is not None,
        "pid": pid,
        "hud": manual_hud,
        "signal": parse_manual_signal_from_log()
    })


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
    py_exec = sys.executable

    args = [py_exec, "analyzer_manual.py"]
    if mode == "auto":
        args.append("--auto")
    elif mode == "top":
        args.extend(["--top", str(body.get("top_count", 5))])
    elif mode == "pair" and pair:
        args.append(pair)
    else:
        args.append("--auto")

    with open(MANUAL_LOG_FILE, "a", encoding="utf-8") as out:
        subprocess.Popen(args, cwd=str(BASE_DIR), stdout=out, stderr=out, start_new_session=True)

    await asyncio.sleep(1.0)
    return web.json_response({
        "success": True,
        "message": f"Ручной анализатор запущен: {' '.join(args[1:])}",
        "pid": get_process_pid("analyzer_manual.py")
    })


async def handle_manual_stop(request: web.Request) -> web.Response:
    """RU: Остановка ручного анализатора."""
    pid = get_process_pid("analyzer_manual.py")
    if not pid:
        return web.json_response({"success": True, "message": "Ручной анализатор не был запущен"})

    try:
        os.kill(pid, signal.SIGTERM)
        await asyncio.sleep(0.5)
        if is_manual_running():
            os.kill(pid, signal.SIGKILL)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

    return web.json_response({"success": True, "message": "Ручной анализатор остановлен"})


async def handle_manual_logs(request: web.Request) -> web.Response:
    """RU: Логи ручного анализатора с цветной ANSI-разметкой."""
    try:
        limit = int(request.query.get("lines", 100))
    except ValueError:
        limit = 100

    raw_lines = read_file_tail(MANUAL_LOG_FILE, limit)
    html_lines = [ansi_to_html(line.rstrip("\r\n")) for line in raw_lines]
    return web.json_response({
        "file": str(MANUAL_LOG_FILE.name),
        "count": len(raw_lines),
        "html": "<br>\n".join(html_lines),
        "raw": "".join(raw_lines)
    })


# =====================================================================
# FRONTEND HTML TEMPLATE
# RU: Одностраничный интерфейс панели с темной темой и вкладками.
# EN: Single-page dark theme dashboard with tabs, real-time polling and editor.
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
      grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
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
      font-size: 26px;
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

    /* Risk indicators */
    .risk-meter {
      display: flex;
      gap: 6px;
      margin-top: 8px;
    }
    .risk-dot {
      width: 18px;
      height: 18px;
      border-radius: 4px;
      background: #21262d;
      border: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 10px;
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
</nav>

<main>
  <!-- TAB 1: HUD DASHBOARD -->
  <div id="tab-hud" class="tab-content active">
    <div class="grid-4">
      <div class="card">
        <div class="card-title">
          <span>Текущий Баланс</span>
          <span id="bal-source" style="font-size: 10px; padding: 2px 6px; border-radius: 4px; background: #21262d;">log</span>
        </div>
        <div id="val-balance" class="card-val">$0.00</div>
        <div id="val-hud-age" style="font-size: 11px; color: #8b949e; margin-top: 4px;">Данные: —</div>
        <div id="val-pnl" class="card-sub">PnL: +$0.00 (+0.0%)</div>
      </div>
      <div class="card">
        <div class="card-title">Винрейт (Серии / Сделки)</div>
        <div id="val-winrates" class="card-val text-green">0.0% / 0.0%</div>
        <div id="val-counts" class="card-sub">Серий: 0 | Сделок: 0 (0W / 0L / 0T)</div>
      </div>
      <div class="card">
        <div class="card-title">Адаптивная лестница x1.3</div>
        <div id="val-adaptive-step" class="card-val text-blue">Шаг 1 / 13</div>
        <div id="val-adaptive-bet" class="card-sub">Ставка: $1.00 | PnL серии: $0.00</div>
      </div>
      <div class="card">
        <div class="card-title">Стратегия и Режим</div>
        <div id="val-strategy" class="card-val" style="font-size: 20px;">FlipCore</div>
        <div id="val-uptime" class="card-sub">Аптайм: —</div>
      </div>
    </div>

    <div class="grid-2">
      <!-- Risk Guards Card -->
      <div class="card">
        <div class="card-title">🛡️ Защитные счетчики рисков</div>
        <div style="margin-bottom: 12px;">
          <div style="display:flex; justify-content:space-between; margin-bottom:4px;">
            <span>Глобальные минусы подряд (пауза при 4):</span>
            <strong id="risk-global-count">0 / 4</strong>
          </div>
          <div id="risk-meter-global" class="risk-meter">
            <div class="risk-dot">1</div>
            <div class="risk-dot">2</div>
            <div class="risk-dot">3</div>
            <div class="risk-dot">4</div>
          </div>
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
          • Сброс ставки к $1.00: при шаге > 6 в серии (шаги 7-13 страхуются)<br>
          • Длительность глобальной паузы: 30 минут<br>
          • Блокировка плохой пары (bad_pairs): 10 минут
        </div>
      </div>

      <!-- Autostop / Drawdown Card -->
      <div class="card">
        <div class="card-title">🛑 Просадка и автостоп</div>
        <table>
          <tr>
            <td>Режим просадки:</td>
            <td id="tbl-dd-mode">—</td>
          </tr>
          <tr>
            <td>Текущая просадка:</td>
            <td id="tbl-dd-current">—</td>
          </tr>
          <tr>
            <td>Порог автостопа:</td>
            <td id="tbl-dd-threshold">—</td>
          </tr>
          <tr>
            <td>Статус:</td>
            <td id="tbl-dd-status">—</td>
          </tr>
        </table>
      </div>

      <!-- Reference & Capital Card -->
      <div class="card">
        <div class="card-title">📈 Капитал & Базовые уровни</div>
        <table>
          <tr>
            <td>Стартовый баланс:</td>
            <td id="tbl-start-bal">$0.00</td>
          </tr>
          <tr>
            <td>Базовый уровень (Reference):</td>
            <td id="tbl-ref-bal">$0.00</td>
          </tr>
          <tr>
            <td>Рабочие часы (МСК):</td>
            <td id="tbl-work-hours">06:00 - 00:00 (МСК)</td>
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
          <label>Базовая ставка адаптива ($):</label>
          <input id="cfg-start-bet" type="number" step="0.5" class="form-control" value="1.0">
        </div>
        <div class="form-group">
          <label>Множитель шага (адаптивный коэффициент):</label>
          <input id="cfg-mult" type="number" step="0.05" class="form-control" value="1.3">
        </div>
        <div class="form-group">
          <label>Максимум шагов в серии:</label>
          <input id="cfg-max-steps" type="number" class="form-control" value="13">
        </div>
        <div class="form-group">
          <label>Сброс ставки к $1.00 после шага:</label>
          <input id="cfg-reset-after" type="number" class="form-control" value="6">
        </div>
        <div class="form-group">
          <label>Глобальная пауза после N минусов подряд:</label>
          <input id="cfg-pause-losses" type="number" class="form-control" value="4">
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
    <div id="manual-signal-card" style="margin-bottom:16px; padding:14px; border-radius:8px; border:1px solid var(--border); background:#0b0e14;">
      <div style="font-size:12px; color:var(--text-dim); text-transform:uppercase;">Последний найденный сигнал (из analyzer_manual.log)</div>
      <div id="manual-signal-text" style="font-size:20px; font-weight:700; margin-top:6px;">—</div>
    </div>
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
        <div style="display: flex; gap: 8px; margin-top: 14px;">
          <button class="btn btn-green" onclick="startManualAnalyzer()">▶ Запустить анализатор</button>
          <button class="btn btn-red" onclick="stopManualAnalyzer()">⏹ Остановить</button>
        </div>
      </div>

      <div class="card">
        <div class="card-title">Метрики ручной сессии (hud_manual.json)</div>
        <table>
          <tr>
            <td>Стратегия ручного анализа:</td>
            <td id="m-val-strat">—</td>
          </tr>
          <tr>
            <td>Текущий шаг адаптива / ставка:</td>
            <td id="m-val-step">Шаг 1 ($1.00)</td>
          </tr>
          <tr>
            <td>Сделок в серии / PnL серии:</td>
            <td id="m-val-pnl">$0.00</td>
          </tr>
          <tr>
            <td>Общий счет сделок:</td>
            <td id="m-val-counts">0W / 0L</td>
          </tr>
        </table>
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
  }

  function toggleAutoScroll() {
    autoScroll = !autoScroll;
    const btn = document.getElementById('autoscroll-btn');
    btn.innerText = autoScroll ? 'Автоскролл: ВКЛ' : 'Автоскролл: ВЫКЛ';
    btn.className = autoScroll ? 'btn btn-blue' : 'btn';
  }

  // Poll HUD telemetry
  async function fetchHUD() {
    try {
      const res = await fetch('/api/hud');
      const d = await res.json();

      document.getElementById('bot-status-badge').innerText = d.status_badge;
      document.getElementById('msk-clock').innerText = d.timestamp_msk + ' МСК';

      document.getElementById('val-balance').innerText = '$' + d.balance.toFixed(2);
            
            const ageEl = document.getElementById('val-hud-age');
            if (d.hud_age_sec > 60) {
                ageEl.innerText = `⚠️ Данные устарели (${d.hud_age_sec} сек)`;
                ageEl.style.color = '#f85149';
            } else {
                ageEl.innerText = `Обновлено: ${d.hud_age_sec} сек назад`;
                ageEl.style.color = '#3fb950';
            }
      document.getElementById('bal-source').innerText = d.balance_source === 'log' ? '⚡ log (realtime)' : 'hud.json';
      
      const pnlEl = document.getElementById('val-pnl');
      pnlEl.innerText = `PnL: ${d.pnl >= 0 ? '+' : ''}$${d.pnl.toFixed(2)} (${d.pnl_pct >= 0 ? '+' : ''}${d.pnl_pct.toFixed(1)}%)`;
      pnlEl.className = d.pnl >= 0 ? 'card-sub text-green' : 'card-sub text-red';

      document.getElementById('val-winrates').innerText = `${d.wr_series.toFixed(1)}% / ${d.wr_trades.toFixed(1)}%`;
      document.getElementById('val-counts').innerText = `Серий: ${d.total_series} | Сделок: ${d.total_trades} (${d.win_trades}W / ${d.loss_trades}L / ${d.ties}T)`;

      document.getElementById('val-adaptive-step').innerText = `Шаг ${d.adaptive_step} / ${d.adaptive_max_steps}`;
      document.getElementById('val-adaptive-bet').innerText = `Ставка: $${d.adaptive_bet.toFixed(2)} | PnL серии: ${d.adaptive_series_pnl >= 0 ? '+' : ''}$${d.adaptive_series_pnl.toFixed(2)}`;

      document.getElementById('val-strategy').innerText = d.strategy_mode;
      document.getElementById('val-uptime').innerText = `Аптайм: ${d.uptime_str}`;

      // Risk Guards
      const gLoss = d.global_consecutive_losses;
      document.getElementById('risk-global-count').innerText = `${gLoss} / ${d.max_consecutive_losses_limit}`;
      const gDots = document.getElementById('risk-meter-global').children;
      for (let i = 0; i < gDots.length; i++) {
        if (i < gLoss) gDots[i].classList.add('filled');
        else gDots[i].classList.remove('filled');
      }

      const pLoss = d.pair_consecutive_losses;
      document.getElementById('risk-pair-count').innerText = `${pLoss} / 2`;
      const pDots = document.getElementById('risk-meter-pair').children;
      for (let i = 0; i < pDots.length; i++) {
        if (i < pLoss) pDots[i].classList.add('filled');
        else pDots[i].classList.remove('filled');
      }

      // Base table
      document.getElementById('tbl-start-bal').innerText = '$' + d.start_balance.toFixed(2);
      document.getElementById('tbl-ref-bal').innerText = '$' + d.ref_balance.toFixed(2);
      document.getElementById('tbl-bot-pid').innerText = d.bot_pid ? `${d.bot_pid} (жив)` : 'не запущен';
      // Autostop info
      document.getElementById('tbl-dd-mode').innerText = d.drawdown_mode || '—';
      const ddPct = d.pnl_pct || 0;
      document.getElementById('tbl-dd-current').innerText = `${ddPct.toFixed(1)}% (${d.pnl >= 0 ? '+' : ''}$${d.pnl.toFixed(2)})`;
      document.getElementById('tbl-dd-threshold').innerText = d.autostop_threshold_str || '—';
      const ddStatus = document.getElementById('tbl-dd-status');
      if (d.autostop_triggered_now) {
          ddStatus.innerText = '⚠️ Порог достигнут (сработает при старте новой серии)';
          ddStatus.style.color = '#f85149';
      } else {
          ddStatus.innerText = '✅ В пределах нормы';
          ddStatus.style.color = '#3fb950';
      }

      // Attempts container
      renderAttempts(d.wins_by_attempt || {});
    } catch (e) {
      console.warn("HUD update error:", e);
    }
  }

  function renderAttempts(attempts) {
    const cont = document.getElementById('attempts-container');
    cont.innerHTML = '';
    for (let step = 1; step <= 13; step++) {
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
      const viewer = document.getElementById('bot-logs-viewer');
      viewer.innerHTML = d.html || 'Логи пусты.';
      if (autoScroll) {
        viewer.scrollTop = viewer.scrollHeight;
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
  async function loadConfig() {
    try {
      const res = await fetch('/api/config');
      fullConfigObj = await res.json();
      document.getElementById('raw-json-editor').value = JSON.stringify(fullConfigObj, null, 2);

      // Populate quick fields
      document.getElementById('cfg-strategy').value = fullConfigObj.strategy_mode || 'FlipCore';
      document.getElementById('cfg-start-bet').value = fullConfigObj.geometric_start_bet || 1.0;
      document.getElementById('cfg-mult').value = fullConfigObj.adaptive_multiplier || 1.3;
      document.getElementById('cfg-max-steps').value = fullConfigObj.adaptive_max_steps || 13;
      document.getElementById('cfg-reset-after').value = fullConfigObj.reset_bet_after_losses || 6;
      document.getElementById('cfg-pause-losses').value = fullConfigObj.pause_after_consecutive_losses || 4;
      document.getElementById('cfg-pause-min').value = fullConfigObj.pause_duration_minutes || 30;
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
    fullConfigObj.strategy_mode = document.getElementById('cfg-strategy').value;
    fullConfigObj.geometric_start_bet = parseFloat(document.getElementById('cfg-start-bet').value);
    fullConfigObj.adaptive_multiplier = parseFloat(document.getElementById('cfg-mult').value);
    fullConfigObj.adaptive_max_steps = parseInt(document.getElementById('cfg-max-steps').value);
    fullConfigObj.reset_bet_after_losses = parseInt(document.getElementById('cfg-reset-after').value);
    fullConfigObj.pause_after_consecutive_losses = parseInt(document.getElementById('cfg-pause-losses').value);
    fullConfigObj.pause_duration_minutes = parseFloat(document.getElementById('cfg-pause-min').value);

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
      const sigEl = document.getElementById('manual-signal-text');
      if (sigEl) {
        if (d.signal && d.signal.pair) {
          const dirColor = d.signal.direction === 'CALL' ? '#3fb950' : '#f85149';
          sigEl.innerHTML = `<span style="color:${dirColor};font-weight:700;">${d.signal.direction || '?'}</span> ${d.signal.pair} @ ${d.signal.price || '?'} <span style="font-size:12px;color:#8b949e;">(payout ${d.signal.payout || '?'}%, WR ${d.signal.wr || '—'}%, EV ${d.signal.ev || '—'}%)</span>`;
        } else {
          sigEl.innerText = 'Сигналов пока нет (ожидание...)';
        }
      }
      const badge = document.getElementById('manual-status-badge');
      if (d.is_running) {
        badge.innerText = `🟢 Запущен (PID: ${d.pid})`;
        badge.className = 'status-badge text-green';
      } else {
        badge.innerText = '❌ Не запущен';
        badge.className = 'status-badge';
      }

      if (d.hud) {
        document.getElementById('m-val-strat').innerText = d.hud.strategy || d.hud.title || '—';
        document.getElementById('m-val-step').innerText = `Шаг ${d.hud.adaptive_step || 1} ($${(d.hud.adaptive_bet || 1.0).toFixed(2)})`;
        document.getElementById('m-val-pnl').innerText = `$${(d.hud.pnl || 0.0).toFixed(2)}`;
        document.getElementById('m-val-counts').innerText = `${d.hud.win_trades || 0}W / ${d.hud.loss_trades || 0}L`;
      }
    } catch (e) {
      console.warn("Manual status error:", e);
    }
  }

  async function startManualAnalyzer() {
    const mode = document.getElementById('manual-mode-select').value;
    const pair = document.getElementById('manual-pair-input').value.trim();
    try {
      const res = await fetch('/api/manual/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode, pair })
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

  // Periodic Auto-refresh loop
  setInterval(() => {
    fetchHUD();
    if (activeTab === 'logs') fetchBotLogs();
    if (activeTab === 'manual') { fetchManualStatus(); fetchManualLogs(); }
  }, 15000);

  // Initial load
  fetchHUD();
  fetchBotLogs();
  loadConfig();
</script>
</body>
</html>
"""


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
    # Manual analyzer control
    app.router.add_get("/api/manual/status", handle_manual_status)
    app.router.add_post("/api/manual/start", handle_manual_start)
    app.router.add_post("/api/manual/stop", handle_manual_stop)
    app.router.add_get("/api/manual/logs", handle_manual_logs)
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
