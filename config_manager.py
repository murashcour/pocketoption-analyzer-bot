# -*- coding: utf-8 -*-
"""
config_manager.py: Управление конфигурацией, валидация SSID, логирование и интерактивное меню.
Configuration management, SSID validation, logging setup, and hierarchical CLI settings menu.

[Arena.ai Agent / Рефакторинг]:
  - RU: Модульное выделение конфигурации и интерактивного двухуровневого меню без прокрутки.
  - EN: Modular extraction of configuration and 2-level compact hierarchical menu without scrolling.
[DeepSeek / Исходный код]:q
  - RU: Базовая структура DEFAULT_CONFIG, валидатор SSID, формат config.json.
  - EN: Base DEFAULT_CONFIG structure, SSID format validator, and config.json parser.
"""
import json
import logging
import os
import sys
import time
import unicodedata
from typing import Optional

# =====================================================================
# [DeepSeek / Исходный код]
# RU: Пути к файлам конфигурации, логам, флагам остановки и SSID.
# EN: File paths for configuration, logs, stop/pause flags, and SSID token.
# =====================================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
CONFIG_DEFAULT_FILE = os.path.join(BASE_DIR, "config.default.json")
LOG_FILE = os.path.join(BASE_DIR, "analyzer_bot.log")
STOP_FLAG = os.path.join(BASE_DIR, "stop.flag")
PAUSE_FLAG = os.path.join(BASE_DIR, "pause.flag")
SSID_FILE = os.path.expanduser("~/.po_ssid")

logger = logging.getLogger("analyzer_bot")
CFG = {}

# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Адаптивные параметры]
# RU: Базовый словарь настроек по умолчанию для всех подсистем бота.
# EN: Default master configuration dictionary for all bot subsystems.
# =====================================================================
DEFAULT_CONFIG = {
    "min_ev": 0.05,
    "min_total_trades": 5,
    "history_updater_enabled": True,
    "history_update_interval_min": 15,
    "history_update_count": 50,
    "history_update_pairs_limit": "state",
    "expiration": 60,
    "strategy_mode": "FlipCore",
    "history_window_hours": 48,            # 48ч для бэктеста по истории / 48h history window
    "history_window_minutes": 2880,        # 48ч в минутах / 48h in minutes
    "recalc_interval_sec": 18000,          # 5ч — интервал пересчёта / 5h recalc interval
    "recalc_pause_sec": 0,                  # 0с — без долгой паузы, быстрый бэктест из локальных файлов (~2-3с)
    "sr_cci_no_signal_pause_sec": 2,
    "sr_cci_left": 4,
    "sr_cci_right": 2,
    "sr_cci_trend_filter_enabled": False,
    "sr_cci_trend_tf": 300,
    "sr_cci_adx_filter_enabled": True,
    "sr_cci_adx_max": 25.0,
    "sr_cci_divergence_filter_enabled": True,
    "sr_cci_divergence_lookback": 15,
    "base_percent": 1.0,
    "min_balance_for_percent": 100,
    "fixed_steps": [1.0],
    "martingale_steps_count": 1,
    "analysis_steps": [1, 3, 6],
    "use_fixed_for_long_martingale": True,
    "averaging_enabled": False,
    "averaging_step_sec": 10,
    "averaging_max_steps": 4,
    "averaging_threshold_pct": 0.02,
    "pure_martingale": False,
    "martingale_enabled": False,
    "payout_min": 85,
    "payout_max": 92,
    "payout_min_otc": 90,
    "payout_max_otc": 95,
    "payout_min_real": 85,
    "payout_max_real": 92,
    "include_real": False,
    "min_confirmations": 3,
    "rsi_oversold": 25,
    "rsi_overbought": 75,
    "rsi_bear_max": 45,
    "rsi_bull_min": 55,
    "sr_proximity_percent": 0.05,
    "atr_min_percent": 0.02,
    "skip_before_change_plus": 3,
    "skip_before_change_minus": 2,
    "payout_recheck_sec": 600,
    "max_drawdown_percent": 30,
    "drawdown_mode": "usd",                 # usd (полный риск серии + 30%) / percent (% от Ref)
    "drawdown_buffer_percent": 30.0,        # +30% буфер к риску серии для отыгрыша
    "drawdown_action": "stop",              # stop при просадке после серии / pause
    "drawdown_pause_sec": 1800,
    "drawdown_max_count": 1,
    "max_runtime_hours": 24,
    "max_error_streak": 5,
    "pause_after_losses": 4,
    "pause_after_losses_sec": 1800,
    "pause_after_consecutive_losses": 4,
    "pause_duration_minutes": 30,
    "reset_bet_after_losses": 6,
    "news_enabled": True,
    "news_importance_min": 2,
    "news_pre_pause_min": 5,
    "news_post_pause_min": 10,
    "news_currencies": ["USD", "EUR", "GBP", "JPY"],
    "news_fallback_stop": False,
    "news_update_interval_sec": 3600,
    "double_martingale_enabled": False,
    "max_drawdown_percent_double": 50,
    "step3_wait_analysis": True,
    "step3_pause_between_circles_sec": 30,
    "wait_candle_start_enabled": True,
    "wait_candle_start_step3_4": True,
    "candle_start_max_sec": 8,
    "adaptive_expiration_enabled": True,
    "adaptive_expiration_min": 30,
    "adaptive_expiration_max": 120,
    "atr_period": 14,
    "bad_pairs_enabled": False,
    "bad_pairs_min_series": 10,
    "bad_pairs_min_wr": 40.0,
    "bad_hours_enabled": False,
    "bad_hours_min_series": 10,
    "bad_hours_min_wr": 40.0,
    "balance_tiers_enabled": False,
    "balance_tiers": [
        {"min": 10,   "max": 100,  "base_type": "fixed_steps"},
        {"min": 100,  "max": 500,  "base_type": "usd",     "base_value": 1.0},
        {"min": 500,  "max": 1000, "base_type": "percent", "base_value": 1.0},
        {"min": 1000, "max": None, "base_type": "percent", "base_value": 0.5},
    ],
    "cci_filter_enabled": False,
    "cci_period": 20,
    "cci_overbought": 100,
    "cci_oversold": -100,
    "cci_block_opposite": True,
    "sr_lookback": 0,
    "max_trades_enabled": False,
    "max_trades_count": 100,
    "pair_stats_enabled": True,
    "pair_stats_min_winrate": 50.0,
    "pair_stats_file": "pair_stats_flip_core.json",
    "adx_filter_enabled": False,
    "adx_min": 20.0,
    "squeeze_filter_enabled": False,
    "vwap_filter_enabled": False,
    "log_timezone_offset_hours": 3,
    "take_profit_usd": 0.0,
    "take_profit_percent": 0.0,
    "work_hours_enabled": False,
    "work_hours": [6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23],
    "pause_check_interval_sec": 60,
    "timezone": "Europe/Moscow",
    "drawdown_mode": "percent",
    "max_drawdown_usd_per_steps": {
        "1": 1.0,
        "2": 3.3,
        "3": 8.59,
        "4": 20.76,
        "5": 48.74,
        "6": 113.10,
        "7": 261.13
    },
    "martingale_mode": "classic",
    "geometric_multiplier": 1.3,
    "geometric_max_steps": 13,
    "geometric_start_bet": 1.0,
    "adaptive_martingale": False,
    "adaptive_multiplier": 1.3,
    "adaptive_max_steps": 13,
    "adaptive_profit_threshold": 0.01,
    "flip_core_atr_period": 14,
    "flip_core_atr_mult": 1.0,
    "flip_core_timeframe": 60,
    "flip_core_signal_mode": "flip+reentry",
    "flip_core_min_body_atr": 0.10,
    "flip_core_shock_mult": 2.5,
    "flip_core_chop_lookback": 3,
    "flip_core_reentry_max_dist_atr": 0.8,
    "flip_core_reentry_min_dist_atr": 0.1,
    "flip_core_reentry_gap_bars": 2,
    "no_signal_pause_sec": 2,
    "classic_adx_filter_enabled": True,
    "classic_adx_max": 25.0,
    "classic_divergence_filter_enabled": True,
    "classic_divergence_lookback": 15,
}

# =====================================================================
# [DeepSeek / Исходный код]
# RU: Настройка логгеров (файл analyzer_bot.log + консольный вывод).
# EN: Logging configuration (file handler + console stream handler).
# =====================================================================
def setup_logging():
    def _tz_converter(*args):
        offset_hours = float(CFG.get("log_timezone_offset_hours", 3))
        offset_sec = int(offset_hours * 3600)
        ts = args[-1] if args else time.time()
        return time.gmtime(ts + offset_sec)

    logging.Formatter.converter = _tz_converter

    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setLevel(logging.INFO)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)
    logger.addHandler(ch)


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Функции загрузки, сохранения и сброса настроек config.json.
# EN: Configuration loader, saver, and reset routines for config.json.
# =====================================================================
def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_DEFAULT_FILE):
        try:
            with open(CONFIG_DEFAULT_FILE, 'r', encoding='utf-8') as f:
                cfg.update(json.load(f))
        except Exception as e:
            logger.warning(f"Ошибка чтения config.default.json: {e}")
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                cfg.update(json.load(f))
        except Exception as e:
            logger.warning(f"Ошибка чтения config.json: {e}")
    else:
        save_config(cfg)
    CFG.clear()
    CFG.update(cfg)
    return cfg


def save_config(cfg: dict):
    CFG.clear()
    CFG.update(cfg)
    try:
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.error(f"Ошибка сохранения config.json: {e}")


# RU: Инициализация глобального словаря настроек при импорте модуля
# EN: Initialize master global config dictionary at module import time
load_config()


def reset_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    save_config(cfg)
    logger.info("Настройки сброшены на дефолтные")
    return cfg


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Загрузка и валидация SSID для авторизации на платформе PocketOption.
# EN: SSID token loading and format validation for PocketOption API.
# =====================================================================
def load_ssid() -> Optional[str]:
    ssid = os.environ.get("PO_SSID")
    if ssid:
        return ssid.strip().strip("'\"")
    if os.path.exists(SSID_FILE):
        try:
            with open(SSID_FILE, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    return content.strip("'\"")
        except Exception as e:
            logger.warning(f"Ошибка чтения {SSID_FILE}: {e}")
    return None


def validate_ssid(ssid: str) -> bool:
    if not ssid:
        return False
    try:
        i = ssid.find('{')
        j = ssid.rfind('}')
        if i == -1 or j == -1:
            return False
        obj = json.loads(ssid[i:j+1])
        return "uid" in obj and "isDemo" in obj
    except Exception:
        return False


# =====================================================================
# [Arena.ai Agent / Иерархическое меню]
# RU: Структура категорий интерактивного меню и функции форматирования рамок.
# EN: Interactive hierarchical categories schema and ANSI border formatters.
# =====================================================================
def _dw(s: str) -> int:
    """RU: Вычисление ширины строки с учётом CJK/эмодзи. / EN: Calculate display width for CJK/emojis."""
    w = 0
    for ch in s:
        if unicodedata.east_asian_width(ch) in ("W", "F") or ord(ch) > 0x1F000:
            w += 2
        else:
            w += 1
    return w


def _fmt_line(content: str, width: int = 72) -> str:
    """RU: Форматирование строки внутри рамки ║. / EN: Format content row inside ║ borders."""
    import re
    clean = re.sub(r"\033\[[0-9;]*m", "", content)
    pad = max(0, width - _dw(clean))
    return f"║ {content}{' ' * pad} ║"


def _format_value(val) -> str:
    """RU: Компактный вывод значений параметров. / EN: Compact representation of parameter values."""
    if isinstance(val, bool):
        return "True" if val else "False"
    if isinstance(val, list):
        if len(val) > 6:
            return f"[{val[0]}..{val[-1]}] ({len(val)} шт)"
        return "[" + ", ".join(str(x) for x in val) + "]"
    return str(val)


MENU_CATEGORIES = {
    "1": {
        "title": "🎯 [1] СТРАТЕГИИ ТОРГОВЛИ (Active Strategy & Params)",
        "fields": [
            ("strategy_mode", "Активная стратегия (SR_CCI / Classic / FlipCore)"),
            ("sr_cci_left", "SR_CCI: пивот слева (баров L)"),
            ("sr_cci_right", "SR_CCI: пивот справа (баров R)"),
            ("sr_cci_adx_filter_enabled", "SR_CCI: фильтр тренда ADX <= 25 (True/False)"),
            ("sr_cci_adx_max", "SR_CCI: макс. ADX для входа на отскок (по умолч. 25.0)"),
            ("sr_cci_divergence_filter_enabled", "SR_CCI: фильтр дивергенции CCI (True/False)"),
            ("sr_cci_divergence_lookback", "SR_CCI: глубина поиска дивергенции (свечей)"),
            ("classic_adx_filter_enabled", "Classic: фильтр тренда ADX <= 25 (True/False)"),
            ("classic_adx_max", "Classic: макс. ADX для входа на отскок (по умолч. 25.0)"),
            ("classic_divergence_filter_enabled", "Classic: фильтр дивергенции CCI (True/False)"),
            ("classic_divergence_lookback", "Classic: глубина поиска дивергенции (свечей)"),
            ("sr_cci_trend_filter_enabled", "SR_CCI: тренд-фильтр 5м (True/False)"),
            ("sr_cci_trend_tf", "SR_CCI: ТФ тренда (сек, 300=5м)"),
            ("cci_oversold", "SR_CCI: перепроданность CCI (<X)"),
            ("cci_overbought", "SR_CCI: перекупленность CCI (>X)"),
            ("sr_cci_no_signal_pause_sec", "SR_CCI: пауза при отсутствии сигнала (сек)"),
            ("min_confirmations", "Classic: мин. подтверждений (2-4)"),
            ("rsi_oversold", "Classic: RSI перепроданность (<X)"),
            ("rsi_overbought", "Classic: RSI перекупленность (>X)"),
            ("sr_lookback", "Classic: глубина S/R (свечей, 0=выкл)"),
            ("flip_core_atr_period", "FlipCore: период ATR"),
            ("flip_core_atr_mult", "FlipCore: множитель ATR"),
        ]
    },
    "2": {
        "title": "📈 [2] МАРТИНГЕЙЛ И СТАВКИ (Money Management)",
        "fields": [
            ("adaptive_martingale", "Адаптивная лестница d'Alembert (True/False)"),
            ("geometric_start_bet", "Стартовая ставка шага 1 ($)"),
            ("adaptive_multiplier", "Множитель шага лестницы (1.3)"),
            ("adaptive_max_steps", "Максимум ступеней лестницы (13)"),
            ("adaptive_profit_threshold", "Порог профита для сброса серии ($)"),
            ("fixed_steps", "Фиксированные ставки для классики ($)"),
            ("martingale_mode", "Режим классики (geometric / classic)"),
            ("analysis_steps", "Ступени с обязательным анализом"),
        ]
    },
    "3": {
        "title": "🛡️ [3] РИСК-МЕНЕДЖМЕНТ И ЛИМИТЫ (Safety & Stop-Loss)",
        "fields": [
            ("take_profit_usd", "Тейк-профит в $ за сессию (0 = выкл/бесконечность)"),
            ("take_profit_percent", "Тейк-профит в % от старт. баланса (0 = выкл)"),
            ("drawdown_mode", "Режим просадки (usd = риск лестницы + 30% / percent = % от Ref)"),
            ("drawdown_buffer_percent", "Буфер к риску лестницы (%)"),
            ("drawdown_action", "Действие при просадке (stop / pause)"),
            ("max_drawdown_percent", "Максимальная просадка в режиме percent (%)"),
            ("drawdown_pause_sec", "Пауза при просадке (сек)"),
            ("max_trades_enabled", "Автостоп по количеству сделок (True/False)"),
            ("max_trades_count", "Лимит сделок до автостопа"),
            ("pause_after_losses", "Пауза после N минусов подряд"),
            ("pause_after_losses_sec", "Длительность паузы после минусов (сек)"),
        ]
    },
    "4": {
        "title": "⏱️ [4] ВРЕМЯ И ТОРГОВЫЕ ЧАСЫ (Time & Expiration)",
        "fields": [
            ("expiration", "Экспирация сделки (сек, 60=1м)"),
            ("work_hours_enabled", "Ограничение торговых часов (True/False)"),
            ("work_hours", "Разрешённые часы МСК (напр. 6-23)"),
            ("timezone", "Торговый часовой пояс"),
            ("wait_candle_start_enabled", "Ждать начала свечи перед входом"),
            ("candle_start_max_sec", "Допустимый зазор от старта свечи (сек)"),
        ]
    },
    "5": {
        "title": "💱 [5] ВАЛЮТНЫЕ ПАРЫ И PAYOUT (Assets & Filters)",
        "fields": [
            ("payout_min_otc", "Мин. payout для OTC пар (%)"),
            ("payout_max_otc", "Макс. payout для OTC пар (%)"),
            ("payout_min_real", "Мин. payout для Real пар (%)"),
            ("include_real", "Включать реальные пары (True/False)"),
            ("skip_before_change_plus", "Пропусков без сигнала после ПЛЮСА"),
            ("skip_before_change_minus", "Пропусков без сигнала после МИНУСА"),
            ("pair_stats_enabled", "Фильтровать пары по винрейту (True/False)"),
            ("pair_stats_min_winrate", "Мин. винрейт пары из бэктеста (%)"),
            ("payout_recheck_sec", "Период перепроверки пейаутов (сек)"),
        ]
    },
    "6": {
        "title": "📰 [6] ФИЛЬТР НОВОСТЕЙ (Economic Calendar)",
        "fields": [
            ("news_enabled", "Пауза торговли при важных новостях (True/False)"),
            ("news_importance_min", "Мин. важность новостей (2=Medium, 3=High)"),
            ("news_pre_pause_min", "Пауза ДО выхода новости (мин)"),
            ("news_post_pause_min", "Пауза ПОСЛЕ выхода новости (мин)"),
            ("news_currencies", "Отслеживаемые валюты новостей"),
            ("news_fallback_stop", "Автостоп при сбое календаря новостей"),
        ]
    },
    "7": {
        "title": "⚡ [7] FLIP CORE EV+ (Smart Filters & Re-Entry)",
        "fields": [
            ("flip_core_timeframe", "Рабочий таймфрейм свечей (сек, 30=30с, 60=1м)"),
            ("flip_core_signal_mode", "Режим сигналов (flipOnly / flip+reentry / reentryOnly)"),
            ("flip_core_atr_period", "Период ATR (по умолч. 14)"),
            ("flip_core_atr_mult", "Множитель ATR (по умолч. 1.0)"),
            ("flip_core_use_slope_filter", "1️⃣ Наклон UT line (True/False)"),
            ("flip_core_slope_bars", "1️⃣ Наклон: баров назад (1-3)"),
            ("flip_core_use_min_body_filter", "2️⃣ Мин. тело свечи (True/False)"),
            ("flip_core_min_body_atr", "2️⃣ Мин. тело в долях ATR (0.15)"),
            ("flip_core_use_shock_filter", "3️⃣ Анти-шип/спайк (True/False)"),
            ("flip_core_shock_mult", "3️⃣ Анти-шип: макс. TR в ATR (2.0)"),
            ("flip_core_use_anti_chop", "4️⃣ Анти-чоп пила (True/False)"),
            ("flip_core_chop_lookback", "4️⃣ Анти-чоп: окно проверки баров (5)"),
            ("flip_core_use_vol_corridor", "5️⃣ Волатильностный коридор (True/False)"),
            ("flip_core_use_ema_trend", "6️⃣ Фильтр EMA-тренда (True/False)"),
            ("flip_core_ema_len", "6️⃣ Период EMA (50)"),
            ("flip_core_ema_mode", "6️⃣ Режим EMA (both / priceAbove / slope)"),
            ("flip_core_use_htf_trend", "7️⃣ Старший ТФ HTF-тренд (True/False)"),
            ("flip_core_htf_tf", "7️⃣ HTF таймфрейм (сек, 300=5м, 900=15м)"),
            ("flip_core_reentry_min_dist_atr", "Re-Entry: мин. дистанция до линии (0.1)"),
            ("flip_core_reentry_max_dist_atr", "Re-Entry: макс. дистанция до линии (0.5)"),
        ]
    }
}


# =====================================================================
# [Arena.ai Agent / Компактное меню CLI]
# RU: Отрисовка главного меню (15 строк) и подменю категорий настроек.
# EN: Compact main menu view (15 lines) and interactive submenu loops.
# =====================================================================
def show_main_menu(cfg: dict):
    W = 72
    strat = cfg.get("strategy_mode", "FlipCore")
    exp = cfg.get("expiration", 60)
    ad_on = cfg.get("adaptive_martingale", True)
    if ad_on:
        mm_desc = f"Адаптив x{cfg.get('adaptive_multiplier', 1.3)} (до {cfg.get('adaptive_max_steps', 13)} ст., старт ${cfg.get('geometric_start_bet', 1.0):.2f})"
    else:
        mm_desc = f"Классика ({len(cfg.get('fixed_steps', []))} ст., {cfg.get('martingale_mode', 'classic')})"

    wh_on = cfg.get("work_hours_enabled", False)
    wh = cfg.get("work_hours", [])
    wh_desc = f"{min(wh)}–{max(wh)} МСК (Вкл)" if (wh_on and wh) else ("Выкл" if not wh_on else "—")

    print("\n╔" + "═" * (W + 2) + "╗")
    print(_fmt_line("\033[1m\033[96m🤖 POCKET OPTION ANALYZER BOT — МЕНЮ НАСТРОЕК\033[0m", W))
    print("╠" + "═" * (W + 2) + "╣")
    print(_fmt_line(f"🎯 Стратегия:    \033[1m{strat}\033[0m        ⏱ Экспирация:  {exp} сек", W))
    print(_fmt_line(f"📈 Мартингейл:   {mm_desc}", W))
    print(_fmt_line(f"🕒 Рабочие часы: {wh_desc}", W))
    print("╠" + "═" * (W + 2) + "╣")
    print(_fmt_line(" [1] 🎯 Стратегии торговли (SR_CCI, Classic, FlipCore)", W))
    print(_fmt_line(" [2] 📈 Мартингейл и ставки (Лестница x1.3, классика, ступени)", W))
    print(_fmt_line(" [3] 🛡️ Риск-менеджмент и лимиты (Просадка, автостоп, паузы)", W))
    print(_fmt_line(" [4] ⏱️ Время и торговые часы (Экспирация, Work Hours МСК)", W))
    print(_fmt_line(" [5] 💱 Валютные пары и Payout (Диапазоны, ротация, фильтр WR)", W))
    print(_fmt_line(" [6] 📰 Фильтр новостей (Investing.com / ForexFactory)", W))
    print(_fmt_line(" [7] ⚡ Flip Core EV+ (11 умных фильтров, Re-Entry, EV)", W))
    print("╠" + "═" * (W + 2) + "╣")
    print(_fmt_line(" [Enter] 🚀 ЗАПУСК ТОРГОВЛИ  |  [r] 🔄 Сброс  |  [q] 🛑 Выход", W))
    print("╚" + "═" * (W + 2) + "╝")


def change_parameter(cfg: dict, key: str, current_value, ru_desc: str = ""):
    """RU: Изменение и валидация типа параметра. / EN: Modify and validate parameter value."""
    print(f"\nПараметр: \033[1m{key}\033[0m ({ru_desc})")
    print(f"Текущее значение: \033[1m{_format_value(current_value)}\033[0m")

    if isinstance(current_value, bool):
        val_str = input("Новое значение [y/n/1/0/True/False]: ").strip().lower()
        if val_str in ("y", "yes", "1", "true", "д", "да"):
            new_val = True
        elif val_str in ("n", "no", "0", "false", "н", "нет"):
            new_val = False
        else:
            print("  ⚠️ Не изменено")
            return current_value
    elif key == "strategy_mode":
        val_str = input("Выберите стратегию [1=SR_CCI, 2=Classic, 3=FlipCore]: ").strip()
        strat_map = {"1": "SR_CCI", "2": "Classic", "3": "FlipCore"}
        new_val = strat_map.get(val_str, val_str.upper())
        if new_val not in ("SR_CCI", "CLASSIC", "FLIPCORE"):
            print("  ⚠️ Допустимые: SR_CCI, Classic, FlipCore")
            return current_value
        if new_val == "CLASSIC":
            new_val = "Classic"
        elif new_val == "FLIPCORE":
            new_val = "FlipCore"
    elif isinstance(current_value, int):
        val_str = input("Новое целочисленное значение (или Enter для отмены): ").strip()
        if not val_str:
            return current_value
        try:
            new_val = int(val_str)
        except ValueError:
            print("  ⚠️ Ошибка: ожидалось целое число")
            return current_value
    elif isinstance(current_value, float):
        val_str = input("Новое числовое значение (или Enter для отмены): ").strip().replace(",", ".")
        if not val_str:
            return current_value
        try:
            new_val = float(val_str)
        except ValueError:
            print("  ⚠️ Ошибка: ожидалось число с плавающей точкой")
            return current_value
    elif isinstance(current_value, list):
        val_str = input("Новый список через запятую (напр. 1, 2.3, 5.29) или Enter: ").strip()
        if not val_str:
            return current_value
        try:
            parts = [x.strip() for x in val_str.split(",") if x.strip()]
            if current_value and isinstance(current_value[0], int):
                new_val = [int(x) for x in parts]
            elif current_value and isinstance(current_value[0], float):
                new_val = [float(x.replace(",", ".")) for x in parts]
            else:
                new_val = parts
        except ValueError as e:
            print(f"  ⚠️ Ошибка преобразования: {e}")
            return current_value
    else:
        val_str = input("Новое значение (или Enter для отмены): ").strip()
        if not val_str:
            return current_value
        new_val = val_str

    try:
        cfg[key] = new_val
        save_config(cfg)
        print(f"  ✅ {key} = {_format_value(new_val)}")
        logger.info(f"Настройка изменена: {key} = {new_val}")
        return new_val
    except Exception as e:
        print(f"  ❌ Ошибка: {e}")
        return current_value


def submenu_loop(cat_key: str, cfg: dict):
    """RU: Цикл отображения и навигации подменю. / EN: Submenu interactive display and navigation loop."""
    cat = MENU_CATEGORIES[cat_key]
    while True:
        W = 72
        print("\n╔" + "═" * (W + 2) + "╗")
        print(_fmt_line(f"\033[1m\033[96m{cat['title']}\033[0m", W))
        print("╠" + "═" * (W + 2) + "╣")
        for i, (key, ru_desc) in enumerate(cat["fields"], 1):
            val = _format_value(cfg.get(key, "?"))
            left = f" [{i:2d}] {ru_desc}"
            right = f"\033[1m{val}\033[0m"
            clean_len = _dw(left) + _dw(val) + 3
            pad = max(0, W - clean_len)
            print(f"║ {left}{' ' * pad} = {right} ║")
        print("╠" + "═" * (W + 2) + "╣")
        print(_fmt_line(" [Номер] — Изменить   |   [0 / Enter / q] — Назад в главное меню", W))
        print("╚" + "═" * (W + 2) + "╝")

        choice = input("Выбор: ").strip().lower()
        if choice in ("", "0", "q", "exit", "назад"):
            break
        try:
            idx = int(choice) - 1
            if 0 <= idx < len(cat["fields"]):
                key, ru_desc = cat["fields"][idx]
                change_parameter(cfg, key, cfg.get(key), ru_desc)
            else:
                print(f"  ⚠️ Введите номер от 1 до {len(cat['fields'])}")
        except ValueError:
            print("  ⚠️ Введите номер поля или 0 для возврата")


def settings_menu(cfg: dict) -> dict:
    """RU: Главный цикл иерархического меню настроек. / EN: Main entry loop for hierarchical menu."""
    while True:
        show_main_menu(cfg)
        choice = input("Выбор: ").strip().lower()

        if choice in ("", "start", "go", "s"):
            save_config(cfg)
            CFG.clear()
            CFG.update(cfg)
            return cfg
        if choice == "q":
            print("Выход.")
            sys.exit(0)
        if choice == "r":
            cfg = reset_config()
            CFG.clear()
            CFG.update(cfg)
            print("✅ Настройки сброшены на дефолтные")
            continue

        if choice in MENU_CATEGORIES:
            submenu_loop(choice, cfg)
        else:
            print("  ⚠️ Выберите категорию [1..7], [Enter] для старта или [q] для выхода")
