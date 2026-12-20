#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
analyzer_manual.py: Ручной торговый анализатор с поддержкой всех стратегий и адаптивной лестницы.
Manual trading copilot integrating all strategies (SR_CCI, Classic, FlipCore), auto-scanner,
manual pair selection, configurable trade expiration wait, and adaptive geometric ladder tracking.

[Arena.ai Agent / Интеграция всех стратегий, авто-перебор и ручной режим]:
  - RU: 1. Внедрение всех стратегий (SR_CCI, Classic, FlipCore, ALL) через unified full_analysis;
        2. Два режима выбора пар: ручной ввод/выбор пары или автоматический цикличный перебор;
        3. Настраиваемое время экспирации (1м = 60с, 2м = 120с, 3м = 180с или произвольное);
        4. Пауза после сигнала с таймером обратного отсчета и ожиданием результата (+ / - / 0);
        5. Интеграция адаптивной геометрической лестницы x1.3 (до 13 шагов) и экспорт в hud_manual.json.
  - EN: 1. Full integration of all strategies (SR_CCI, Classic, FlipCore, ALL) via unified full_analysis;
        2. Two asset selection modes: manual pair choice/prompt or automated asset rotation scanner;
        3. Configurable manual expiration delay (1m = 60s, 2m = 120s, 3m = 180s or custom seconds);
        4. Post-signal execution pause with countdown timer awaiting trade outcome (+ / - / 0);
        5. Integrated adaptive geometric x1.3 ladder (up to 13 steps) and live hud_manual.json sync.
[DeepSeek / Исходный код: PATCH_082, PATCH_092c]:
  - RU: Базовая ANSI карточка сигналов, расчет ширины терминала, форматирование пар и чтение баз статистики.
  - EN: ANSI signal card layouts, terminal display width calculations, pair normalization, and stats loaders.
"""
import asyncio
import json
import os
import select
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    from BinaryOptionsToolsV2 import PocketOptionAsync
except ImportError:
    PocketOptionAsync = None

# =====================================================================
# [Arena.ai Agent / Модульный импорт компонентов бота]
# RU: Импорт конфигурации, данных рынка, фильтра новостей и диспетчера стратегий.
# EN: Modular imports of bot configuration, market data, news filter, and strategy router.
# =====================================================================
import analyzer_bot
from candles import get_close, get_high, get_low, get_open
from config_manager import BASE_DIR, CFG, load_config, logger, save_config
from market_data import fetch_candles, get_current_price
from news_filter import check_news_pause
from pairs_manager import (
    EXOTIC_BLACKLIST,
    check_payout,
    get_payout_range,
    load_currency_pairs,
    parse_payout,
)
from strategy_orchestrator import FLIP_CORE_AVAILABLE, full_analysis
from strategy_sr_cci import full_analysis_sr_cci

try:
    from strategy_flip_core import full_analysis_flip_core, calc_ev_quick
except ImportError:
    full_analysis_flip_core = None
    def calc_ev_quick(wr, pay=92.0):
        r = pay / 100.0
        return round((wr / 100.0 * r - (1.0 - wr / 100.0)) * 100.0, 2), round(100.0 / (1.0 + r), 1)

# =====================================================================
# [DeepSeek / Исходный код: Константы и пути к файлам]
# RU: Пути к конфигурации, статистике пар, токену авторизации и HUD.
# EN: File paths for configurations, historical stats databases, SSID, and HUD.
# =====================================================================
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
CLASSIC_STATS = Path(BASE_DIR) / "pair_stats_classic.json"
SR_CCI_STATS = Path(BASE_DIR) / "pair_stats_sr_cci.json"
FLIP_CORE_STATS = Path(BASE_DIR) / "pair_stats_flip_core.json"
PAYOUT_CACHE = Path(BASE_DIR) / "pair_payouts.json"
HUD_MANUAL_JSON = Path(BASE_DIR) / "hud_manual.json"
MANUAL_ACTION_FILE = Path(BASE_DIR) / "manual_action.txt"
SSID_FILE = os.path.expanduser("~/.po_ssid")
PAYOUT_TTL = 600

# ANSI-цвета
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

# Список популярных ликвидных OTC-пар по умолчанию
DEFAULT_OTC_PAIRS = [
    "EURUSD_otc", "GBPUSD_otc", "USDJPY_otc", "AUDUSD_otc",
    "USDCAD_otc", "USDCHF_otc", "NZDUSD_otc", "EURGBP_otc",
    "EURJPY_otc", "GBPJPY_otc", "AUDJPY_otc", "CADJPY_otc",
    "CHFJPY_otc", "EURAUD_otc", "EURCAD_otc", "GBPAUD_otc",
    "GBPCAD_otc", "AUDCAD_otc", "NZDJPY_otc", "AUDNZD_otc"
]


# =====================================================================
# [Arena.ai Agent / Состояние ручной сессии и лестницы]
# RU: Хранилище сессионной статистики, баланса и шагов адаптивной лестницы x1.3.
# EN: Manual session state storage managing balance, stats, and adaptive x1.3 ladder.
# =====================================================================
class ManualTraderState:
    """RU: Состояние советника и торговой сессии. / EN: Manual session trader state."""

    def __init__(self, cfg: Optional[dict] = None, **kwargs):
        if cfg is None:
            cfg = {}
        cfg = dict(cfg)
        cfg.update(kwargs)
        self.cfg = cfg
        self.start_balance = 0.0
        self.current_balance = 0.0
        self.started_wall = time.time()
        self.start_ts = time.time()

        # Статистика сделок
        self.wins = 0
        self.losses = 0
        self.skips = 0
        self.series_wins = 0
        self.series_losses = 0
        self.wins_by_attempt: Dict[int, int] = {i: 0 for i in range(1, 14)}

        # Режим мани-менеджмента (Money Management Mode):
        # 1. 'compensation' - Догон на компенсацию (лестница с шагом и коэффициентом, откат на 1 шаг назад при WIN)
        # 2. 'martingale'   - Классический мартингейл (умножение на коэффициент, сброс на шаг 1 при любом WIN)
        # 3. 'flat'         - Фикса (фиксированная ставка без догона, шаг всегда 1)
        raw_mode = str(cfg.get("bet_mode") or cfg.get("money_management_mode") or "").strip().lower()
        if raw_mode in ("flat", "фикса", "fixed"):
            self.bet_mode = "flat"
        elif raw_mode in ("martingale", "мартингейл", "classic"):
            self.bet_mode = "martingale"
        elif raw_mode in ("compensation", "компенсация", "adaptive"):
            self.bet_mode = "compensation"
        else:
            self.bet_mode = "compensation" if cfg.get("adaptive_martingale", True) else "martingale"

        self.start_bet = float(cfg.get("geometric_start_bet", cfg.get("fixed_bet", 1.0)))

        if self.bet_mode == "compensation":
            self.multiplier = float(cfg.get("adaptive_multiplier", cfg.get("bet_multiplier", 1.3)))
            self.max_steps = int(cfg.get("adaptive_max_steps", cfg.get("bet_max_steps", 13)))
        elif self.bet_mode == "martingale":
            self.multiplier = float(cfg.get("martingale_multiplier", cfg.get("bet_multiplier", 2.0)))
            self.max_steps = int(cfg.get("martingale_steps_count", cfg.get("bet_max_steps", 5)))
        else:  # flat
            self.multiplier = 1.0
            self.max_steps = 1

        self.adaptive_enabled = (self.bet_mode != "flat")
        self.profit_threshold = float(cfg.get("adaptive_profit_threshold", 0.01))

        self.cur_step = 1
        self.cur_bet = self.start_bet
        self.series_pnl = 0.0
        self.series_trades = 0

        # Настройки ручной торговли
        self.deal_duration_sec = int(cfg.get("manual_deal_duration_sec", cfg.get("expiration", 60)))
        self.strategy_mode = cfg.get("strategy_mode") or cfg.get("strategy") or "SR_CCI"
        self.min_payout = float(cfg.get("payout_min_otc", 80.0))

        # Данные по последней сделке для HUD
        self.last_deal_info: Dict[str, Any] = {
            "pair": "",
            "signal": "",
            "signal_text": "",
            "expiration_sec": self.deal_duration_sec,
            "waiting_outcome": False,
        }
        self.write_hud()

    def get_bet_mode_label(self) -> str:
        """RU: Человекопонятное название активного режима ставок."""
        if self.bet_mode == "flat":
            return f"Фикса (${self.start_bet:.2f})"
        elif self.bet_mode == "martingale":
            return f"Мартингейл (до {self.max_steps} ст., x{self.multiplier:.2f})"
        else:
            return f"Догон на компенсацию (до {self.max_steps} ст., x{self.multiplier:.2f})"

    def get_bet(self) -> float:
        """RU: Текущая ставка по выбранному режиму мани-менеджмента."""
        if self.bet_mode == "flat":
            return round(self.start_bet, 2)
        bet = self.start_bet * (self.multiplier ** (self.cur_step - 1))
        return round(bet, 2)

    def on_win(self, payout_pct: float) -> Tuple[float, bool]:
        """
        RU: Обработка победы (+).
            - 'flat': сброс серии в шаг 1.
            - 'martingale': сброс в шаг 1 при любой победе (серия полностью выиграна).
            - 'compensation': откат на 1 шаг назад; сброс серии при PnL >= threshold.
        """
        bet = self.get_bet()
        profit = round(bet * (payout_pct / 100.0), 2)
        self.wins += 1
        self.series_pnl = round(self.series_pnl + profit, 2)
        self.series_trades += 1
        prev_step = self.cur_step
        self.wins_by_attempt[prev_step] = self.wins_by_attempt.get(prev_step, 0) + 1

        series_reset = False
        if self.bet_mode in ("flat", "martingale"):
            self.series_wins += 1
            self.cur_step = 1
            self.cur_bet = self.start_bet
            self.series_pnl = 0.0
            self.series_trades = 0
            series_reset = True
        else:  # compensation
            if self.series_pnl >= self.profit_threshold:
                self.series_wins += 1
                self.cur_step = 1
                self.cur_bet = self.start_bet
                self.series_pnl = 0.0
                self.series_trades = 0
                series_reset = True
            else:
                self.cur_step = max(1, self.cur_step - 1)
                self.cur_bet = self.get_bet()

        self.write_hud()
        return profit, series_reset

    def on_loss(self) -> Tuple[float, bool]:
        """
        RU: Обработка поражения (-).
            - 'flat': ставка не растет (шаг остается 1).
            - 'martingale' / 'compensation': подъем на 1 шаг до max_steps.
        """
        bet = self.get_bet()
        self.losses += 1
        self.series_pnl = round(self.series_pnl - bet, 2)
        self.series_trades += 1

        series_failed = False
        if self.bet_mode == "flat":
            self.cur_step = 1
            self.cur_bet = self.start_bet
        else:
            self.cur_step += 1
            if self.cur_step > self.max_steps:
                self.series_losses += 1
                self.cur_step = 1
                self.cur_bet = self.start_bet
                self.series_pnl = 0.0
                self.series_trades = 0
                series_failed = True
            else:
                self.cur_bet = self.get_bet()

        self.write_hud()
        return bet, series_failed

    def on_skip(self):
        """RU: Пропуск сигнала / возврат (0). / EN: Signal skip or push (0)."""
        self.skips += 1
        self.write_hud()

    def reset_series(self):
        """RU: Ручной сброс серии к шагу 1. / EN: Reset active series to step 1."""
        self.cur_step = 1
        self.cur_bet = self.start_bet
        self.series_pnl = 0.0
        self.series_trades = 0
        self.write_hud()

    def write_hud(self):
        """RU: Экспорт состояния в hud_manual.json. / EN: Write state to hud_manual.json."""
        now = time.time()
        up = int(now - self.started_wall)
        uh, um = divmod(up // 60, 60)
        up_str = f"{uh}ч {um}м" if uh > 0 else f"{um}м"

        ts = self.series_wins + self.series_losses
        tt = self.wins + self.losses
        wr_s = (self.series_wins / ts * 100.0) if ts > 0 else 0.0
        wr_t = (self.wins / tt * 100.0) if tt > 0 else 0.0
        pnl = (self.current_balance - self.start_balance) if self.start_balance > 0 else 0.0

        data = {
            "timestamp": now,
            "title": f"🎯 MANUAL ANALYZER [{self.strategy_mode}]",
            "pnl": round(pnl, 2),
            "uptime_str": up_str,
            "start_balance": round(self.start_balance, 2),
            "balance": round(self.current_balance, 2),
            "wr_series": round(wr_s, 1),
            "wr_trades": round(wr_t, 1),
            "total_series": ts,
            "total_wins": self.series_wins,
            "total_losses": self.series_losses,
            "total_trades": tt,
            "win_trades": self.wins,
            "loss_trades": self.losses,
            "skips": self.skips,
            "strategy": self.strategy_mode,
            "bet_mode": self.bet_mode,
            "bet_mode_label": self.get_bet_mode_label(),
            "bet_multiplier": self.multiplier,
            "bet_max_steps": self.max_steps,
            "adaptive_step": self.cur_step,
            "adaptive_bet": self.get_bet(),
            "adaptive_series_pnl": round(self.series_pnl, 2),
            "series_trades": getattr(self, "series_trades", 0),
            "deal_duration_sec": self.deal_duration_sec,
            "wins_by_attempt": {str(k): v for k, v in self.wins_by_attempt.items()},
            "last_deal_pair": getattr(self, "last_deal_info", {}).get("pair", ""),
            "last_deal_signal": getattr(self, "last_deal_info", {}).get("signal", ""),
            "last_deal_signal_text": getattr(self, "last_deal_info", {}).get("signal_text", ""),
            "last_deal_expiration": getattr(self, "last_deal_info", {}).get("expiration_sec", self.deal_duration_sec),
            "waiting_outcome": getattr(self, "last_deal_info", {}).get("waiting_outcome", False),
            "signal_ts": getattr(self, "last_deal_info", {}).get("signal_ts", 0.0),
            "countdown_sec": getattr(self, "last_deal_info", {}).get("countdown_sec", 0),
            "last_deal_bet": getattr(self, "last_deal_info", {}).get("bet", self.get_bet()),
        }
        try:
            HUD_MANUAL_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            logger.debug(f"write_hud: {e}")


# =====================================================================
# [DeepSeek / Исходный код: Вспомогательные функции загрузки]
# RU: Загрузка токена SSID, баз статистики и кеша доходности.
# EN: Loaders for SSID credentials, pair statistics databases, and payout cache.
# =====================================================================
def load_ssid(interactive: bool = True) -> str:
    """RU: Загрузка SSID токена PocketOption. / EN: Read PocketOption SSID token."""
    s = os.getenv("PO_SSID", "").strip()
    if not s and os.path.exists(SSID_FILE):
        try:
            with open(SSID_FILE, "r", encoding="utf-8") as f:
                s = f.read().strip()
        except Exception:
            pass
    if not s and interactive and sys.stdin.isatty():
        try:
            print("\n🔑 SSID токен не найден в PO_SSID или ~/.po_ssid.")
            val = input("👉 Введите SSID токен PocketOption (или Enter для выхода): ").strip()
            if val:
                s = val
                try:
                    with open(SSID_FILE, "w", encoding="utf-8") as f:
                        f.write(s)
                    print(f"✅ Токен сохранён в {SSID_FILE}")
                except Exception:
                    pass
        except (EOFError, KeyboardInterrupt):
            pass
    return s


def load_cfg() -> dict:
    """RU: Загрузка config.json. / EN: Read master config.json."""
    if not os.path.exists(CONFIG_FILE):
        print(f"❌ config.json не найден: {CONFIG_FILE}")
        sys.exit(1)
    try:
        return json.loads(Path(CONFIG_FILE).read_text(encoding="utf-8"))
    except Exception as e:
        print(f"❌ Ошибка чтения config.json: {e}")
        return dict(CFG)


def load_stats_file(path: Path) -> dict:
    """RU: Загрузка файла статистики пар. / EN: Load pair performance JSON file."""
    if not path.exists():
        return {}
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            return {}
        for p, st in d.items():
            if isinstance(st, dict) and "total" not in st:
                w = int(st.get("wins", 0) or 0)
                l = int(st.get("losses", 0) or 0)
                if w or l:
                    st["total"] = w + l
        return d
    except Exception:
        return {}


def load_payout_cache() -> dict:
    """RU: Загрузка кеша выплат pair_payouts.json. / EN: Read payout cache if fresh."""
    if not PAYOUT_CACHE.exists():
        return {}
    try:
        d = json.loads(PAYOUT_CACHE.read_text(encoding="utf-8"))
        if time.time() - d.get("_ts", 0) > PAYOUT_TTL:
            return {}
        return d
    except Exception:
        return {}


def save_payout_cache(data: dict):
    """RU: Сохранение кеша выплат. / EN: Write payout cache to disk."""
    try:
        data["_ts"] = time.time()
        PAYOUT_CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def get_pair_winrates(pair: str) -> dict:
    """
    RU: Получение винрейтов по паре из баз данных всех трех стратегий.
    EN: Fetch winrates for asset across all three strategy performance databases.
    """
    out = {}
    for name, path in [
        ("Classic", CLASSIC_STATS),
        ("SR_CCI", SR_CCI_STATS),
        ("FlipCore", FLIP_CORE_STATS),
    ]:
        stats = load_stats_file(path)
        rec = stats.get(pair) or stats.get(pair.upper()) or stats.get(pair.lower())
        if rec and isinstance(rec, dict):
            wr = rec.get("winrate") or rec.get("series_winrate")
            tot = rec.get("total") or rec.get("series_total") or 0
            if wr is not None:
                out[name] = (float(wr), int(tot))
    return out


def normalize_pair(raw: str) -> str:
    """
    RU: Приведение имени пары к стандарту (EURUSD -> EURUSD_otc).
    EN: Normalize pair string to broker format (EURUSD -> EURUSD_otc).
    """
    raw = raw.strip()
    if "_" in raw:
        base, suffix = raw.rsplit("_", 1)
        return f"{base.upper()}_{suffix.lower()}"
    return f"{raw.upper()}_otc"


def display_width(s: str) -> int:
    """RU: Визуальная ширина строки с учетом эмодзи. / EN: Visual width calculation for terminal."""
    import unicodedata
    w = 0
    for ch in s:
        if unicodedata.east_asian_width(ch) in ("W", "F") or ord(ch) > 0x1F000:
            w += 2
        else:
            w += 1
    return w


def line_box(content: str, width: int = 56) -> str:
    """RU: Обрамление строки в рамку карточки. / EN: Wrap string inside ANSI terminal box frame."""
    import re
    clean = re.sub(r"\033\[[0-9;]*m", "", content)
    pad = max(0, width - display_width(clean))
    return f"║ {content}{' ' * pad} ║"


# =====================================================================
# [Arena.ai Agent / Взаимодействие с Web-панелью и таймер экспирации]
# RU: Проверка команд из Web-панели (manual_action.txt) и обратный отсчет сделки.
# EN: Live IPC handler for Web Panel commands and deal expiration countdown.
# =====================================================================
def check_manual_action_file() -> Optional[str]:
    """
    RU: Проверка наличия файла manual_action.txt (команда из Web-панели).
    EN: Check for manual_action.txt presence (command from Web Panel).
    """
    if MANUAL_ACTION_FILE.exists():
        try:
            cmd = MANUAL_ACTION_FILE.read_text(encoding="utf-8").strip().lower()
            MANUAL_ACTION_FILE.unlink(missing_ok=True)
            if cmd:
                return cmd
        except Exception:
            pass
    return None


def extract_active_signal(
    results: Dict[str, Tuple[Optional[str], Optional[float], str]],
    primary_strategy: str = "SR_CCI"
) -> str:
    """
    RU: Извлечение активного направления сигнала (CALL или PUT) для карточки и таймера.
    EN: Extract active signal direction (CALL or PUT) for outcome card and countdown.
    """
    if primary_strategy in results and results[primary_strategy][0] in ("CALL", "PUT"):
        return results[primary_strategy][0]
    for strat, (s, p, r) in results.items():
        if s in ("CALL", "PUT"):
            return s
    return "CALL"


def wait_expiration_countdown(
    duration_sec: int,
    pair: str = "",
    signal: str = "",
    state: Optional["ManualTraderState"] = None
) -> bool:
    """
    RU: Обратный отсчет экспирации. Записывает информацию об активной сделке в hud_manual.json
        сразу при старте отсчёта и на каждом тике. Нажатие Enter или отправка действия из Web-панели
        завершает ожидание досрочно.
    EN: Expiration countdown. Writes active trade info to hud_manual.json on start and each tick.
        Bypassed by Enter or Web Panel manual action.
    """
    if duration_sec <= 0:
        return False

    sig_text = "ВВЕРХ (CALL)" if signal in ("CALL", "ВВЕРХ") else ("ВНИЗ (PUT)" if signal in ("PUT", "ВНИЗ") else str(signal))
    sig_info = ""
    if signal:
        if signal in ("CALL", "ВВЕРХ"):
            sig_info = f" | {GREEN}{BOLD}🟢 ВВЕРХ (CALL){RESET}"
        elif signal in ("PUT", "ВНИЗ"):
            sig_info = f" | {RED}{BOLD}🔴 ВНИЗ (PUT){RESET}"
        else:
            sig_info = f" | {YELLOW}{BOLD}{signal}{RESET}"

    now_start = time.time()
    if state is not None:
        state.last_deal_info = {
            "pair": pair,
            "signal": signal,
            "signal_text": sig_text,
            "expiration_sec": duration_sec,
            "waiting_outcome": True,
            "bet": state.get_bet(),
            "step": state.cur_step,
            "signal_ts": now_start,
            "countdown_sec": duration_sec,
        }
        state.write_hud()

    pair_info = f" {CYAN}{BOLD}{pair}{RESET}" if pair else ""
    print(f"\n⏳ Ожидание экспирации сделки{pair_info}{sig_info} ({duration_sec} сек)...")
    print(f"{GRAY}   (Вы можете нажать Enter или кнопку в Web-панели для досрочного ввода результата){RESET}")
    start = time.time()
    last_hud_tick = start

    while True:
        elapsed = time.time() - start
        remaining = int(duration_sec - elapsed)

        # Регулярный тик HUD (каждую секунду)
        now_cur = time.time()
        if state is not None and (now_cur - last_hud_tick >= 1.0 or remaining <= 0):
            state.last_deal_info["countdown_sec"] = max(0, remaining)
            state.last_deal_info["waiting_outcome"] = True
            state.write_hud()
            last_hud_tick = now_cur

        if remaining <= 0:
            sys.stdout.write(f"\r   [{GREEN}{'█'*20}{RESET}] 00:00 — {BOLD}Экспирация завершена!{RESET}                     \n\n")
            sys.stdout.flush()
            # Звуковой сигнал терминала
            sys.stdout.write("\a")
            sys.stdout.flush()
            if state is not None:
                state.last_deal_info["countdown_sec"] = 0
                state.last_deal_info["waiting_outcome"] = True
                state.write_hud()
            return False

        mins, secs = divmod(remaining, 60)
        bar_len = 20
        filled = int((elapsed / duration_sec) * bar_len)
        bar = f"{CYAN}{'█' * filled}{RESET}{GRAY}{'░' * (bar_len - filled)}{RESET}"
        sys.stdout.write(f"\r   [{bar}] {mins:02d}:{secs:02d} осталось... ")
        sys.stdout.flush()

        # Проверка команды из Web-панели
        if MANUAL_ACTION_FILE.exists():
            sys.stdout.write(f"\r   ⏩ {YELLOW}Команда получена из Web-панели, досрочный переход к результату.{RESET}                  \n\n")
            sys.stdout.flush()
            if state is not None:
                state.last_deal_info["countdown_sec"] = max(0, remaining)
                state.last_deal_info["waiting_outcome"] = True
                state.write_hud()
            return True

        # Проверка нажатия Enter без блокировки (только если stdin интерактивен)
        if sys.stdin.isatty():
            try:
                rlist, _, _ = select.select([sys.stdin], [], [], 0.5)
                if rlist:
                    sys.stdin.readline()
                    sys.stdout.write(f"\r   ⏩ {YELLOW}Таймер пропущен пользователем.{RESET}                              \n\n")
                    sys.stdout.flush()
                    if state is not None:
                        state.last_deal_info["countdown_sec"] = max(0, remaining)
                        state.last_deal_info["waiting_outcome"] = True
                        state.write_hud()
                    return True
            except Exception:
                time.sleep(0.5)
        else:
            time.sleep(0.5)


# =====================================================================
# [Arena.ai Agent / Интеграция всех аналитических ядер]
# RU: Вызов анализа по стратегии (SR_CCI, Classic, FlipCore или ALL) с единой логикой.
# EN: Execute strategy analysis (SR_CCI, Classic, FlipCore, or ALL) with unified logic.
# =====================================================================
async def analyze_pair_unified(
    client,
    pair: str,
    cfg: dict,
    mode: str = "ACTIVE"
) -> Dict[str, Tuple[Optional[str], Optional[float], str]]:
    """
    RU: Анализ пары в полном соответствии с analyzer_bot.py.
        Поддерживает режимы: "SR_CCI", "Classic", "FlipCore", "ALL", "ACTIVE".
    EN: Single-pair analysis fully adhering to analyzer_bot.py logic.
        Supports: "SR_CCI", "Classic", "FlipCore", "ALL", "ACTIVE".
    """
    results: Dict[str, Tuple[Optional[str], Optional[float], str]] = {}

    target_strategies = []
    if mode == "ALL":
        target_strategies = ["SR_CCI", "Classic"]
        if FLIP_CORE_AVAILABLE:
            target_strategies.append("FlipCore")
    elif mode == "ACTIVE":
        target_strategies = [cfg.get("strategy_mode", "SR_CCI")]
    else:
        target_strategies = [mode]

    original_mode = CFG.get("strategy_mode")

    for strat in target_strategies:
        CFG["strategy_mode"] = strat
        t0 = time.time()
        try:
            sig, price, reason = await asyncio.wait_for(full_analysis(client, pair), timeout=25)
            results[strat] = (sig, price, reason)
        except asyncio.TimeoutError:
            results[strat] = (None, None, "TIMEOUT (25s)")
        except Exception as e:
            results[strat] = (None, None, f"ERR:{type(e).__name__}")

    # Восстановление исходного режима
    if original_mode:
        CFG["strategy_mode"] = original_mode

    return results


# =====================================================================
# [Arena.ai Agent + DeepSeek / Отрисовка карточки сигнала]
# RU: Отрисовка детальной ANSI-карточки сигнала, рекомендаций ставок и лестницы.
# EN: Formatted ANSI card displaying signal direction, entry price, and bet ladder.
# =====================================================================
def print_signal_card(
    pair: str,
    results: Dict[str, Tuple[Optional[str], Optional[float], str]],
    state: ManualTraderState,
    payout: Optional[float] = None,
    primary_strategy: str = "SR_CCI"
):
    """
    RU: Вывод ANSI-карточки торгового сигнала и параметров ордера.
    EN: Output comprehensive ANSI trade signal card and order parameters.
    """
    W = 56
    top = "╔" + "═" * (W + 2) + "╗"
    sep = "╠" + "═" * (W + 2) + "╣"
    bot = "╚" + "═" * (W + 2) + "╝"

    # Определение итогового сигнала
    final_sig = None
    final_price = None
    final_reason = "NO_SIGNAL"

    if primary_strategy in results:
        final_sig, final_price, final_reason = results[primary_strategy]
    else:
        # При ALL берем первый найденный сигнал
        for strat, (s, p, r) in results.items():
            if s in ("CALL", "PUT"):
                final_sig, final_price, final_reason = s, p, r
                primary_strategy = strat
                break

    lines = [
        top,
        line_box(f"{BOLD}{CYAN}🎯 POCKET OPTION — ТОРГОВЫЙ СИГНАЛ (M1){RESET}", W),
        sep,
        line_box(f"Пара:            {BOLD}{WHITE}{pair}{RESET}   (Payout: {GREEN}{payout or 92:.0f}%{RESET})", W),
    ]

    if final_price:
        lines.append(line_box(f"Текущая цена:    {final_price:.5f}", W))

    # Визуализация направления
    if final_sig == "CALL":
        dir_str = f"{BOLD}{BLUE}⬆ CALL (ВВЕРХ / BUY){RESET}"
    elif final_sig == "PUT":
        dir_str = f"{BOLD}{RED}⬇ PUT (ВНИЗ / SELL){RESET}"
    else:
        dir_str = f"{GRAY}⏸ НЕТ СИГНАЛА ({final_reason}){RESET}"

    lines.append(line_box(f"Направление:     {dir_str}", W))
    lines.append(sep)

    # Параметры сделки и лестницы
    exp_min = state.deal_duration_sec // 60
    exp_rem = state.deal_duration_sec % 60
    exp_str = f"{exp_min}м {exp_rem}с" if exp_rem > 0 else f"{exp_min} мин ({state.deal_duration_sec}с)"
    bet = state.get_bet()

    lines.append(line_box(f"{BOLD}ПАРАМЕТРЫ ВХОДА (ОТКРЫВАЙ ВРУЧНУЮ):{RESET}", W))
    lines.append(line_box(f"👉 Экспирация:   {BOLD}{YELLOW}{exp_str}{RESET} (1м/2м/3м на ваш выбор)", W))
    if state.bet_mode == "flat":
        lines.append(line_box(f"👉 Ставка:       {BOLD}{GREEN}${bet:.2f}{RESET} (Фикса, без догона)", W))
    else:
        lines.append(line_box(f"👉 Ставка:       {BOLD}{GREEN}${bet:.2f}{RESET} (Шаг {state.cur_step}/{state.max_steps}, x{state.multiplier}) [{state.bet_mode}]", W))
    if state.series_pnl != 0.0:
        lines.append(line_box(f"👉 PnL серии:    {state.series_pnl:+.2f}$ (сброс в шаг 1 при > 0)", W))
    lines.append(sep)

    # Сигналы по всем стратегиям
    lines.append(line_box(f"{BOLD}АНАЛИЗ СТРАТЕГИЙ:{RESET}", W))
    for strat_name, (sig, p, r) in results.items():
        if sig == "CALL":
            s_disp = f"{BLUE}CALL ⬆{RESET}"
        elif sig == "PUT":
            s_disp = f"{RED}PUT ⬇{RESET}"
        else:
            s_disp = f"{GRAY}— ({r}){RESET}"
        lines.append(line_box(f"  • {strat_name:<10}: {s_disp}", W))

    # Исторический винрейт и математическое ожидание (EV+)
    winrates = get_pair_winrates(pair)
    if winrates:
        lines.append(sep)
        lines.append(line_box(f"{BOLD}📊 МАТЕМАТИЧЕСКОЕ ОЖИДАНИЕ (EV+) & WINRATE:{RESET}", W))
        pay_val = payout or 92.0
        for s_name, (wr, tot) in winrates.items():
            ev, be_wr = calc_ev_quick(wr, pay_val)
            c_wr = GREEN if wr >= be_wr else (YELLOW if wr >= 50 else RED)
            ev_str = f"{GREEN}{ev:+.1f}%{RESET}" if ev > 0 else f"{RED}{ev:+.1f}%{RESET}"
            lines.append(line_box(f"  • {s_name:<9}: WR {c_wr}{wr:4.1f}%{RESET} | EV {ev_str} (BE: {be_wr:.1f}%)", W))

    lines.append(sep)
    lines.append(line_box(f"{YELLOW}⚠️  Откройте сделку в терминале PocketOption.{RESET}", W))
    lines.append(bot)

    # Звуковой сигнал при наличии сигнала
    if final_sig in ("CALL", "PUT"):
        sys.stdout.write("\a")
        sys.stdout.flush()

    print("\n" + "\n".join(lines) + "\n")


# =====================================================================
# [Arena.ai Agent / Диалог подтверждения результата сделки]
# RU: Пауза после сигнала: ожидание пользовательского ввода результата (+ / - / 0).
# EN: Interactive prompt pausing execution until user reports outcome (+ / - / 0).
# =====================================================================
def prompt_trade_outcome(
    pair: str,
    state: ManualTraderState,
    payout: float = 92.0,
    signal: str = "CALL",
    expiration_sec: int = 60
) -> str:
    """
    RU: Блокирующая пауза после сигнала до явного ввода пользователем:
        [+] WIN, [-] LOSS, [0] ПРОПУСК/НИЧЬЯ, [q] ВЫХОД В МЕНЮ.
        Ярко выделяет пару, направление сделки (ВВЕРХ/ВНИЗ) и время экспирации.
    EN: Blocking pause awaiting user's trade outcome response (+ / - / 0 / q)
        with prominently highlighted pair, signal direction (UP/DOWN) and expiration.
    """
    if signal in ("CALL", "ВВЕРХ"):
        sig_badge = f"{GREEN}{BOLD}🟢 ВВЕРХ (CALL){RESET}"
        sig_simple = "ВВЕРХ (CALL)"
    elif signal in ("PUT", "ВНИЗ"):
        sig_badge = f"{RED}{BOLD}🔴 ВНИЗ (PUT){RESET}"
        sig_simple = "ВНИЗ (PUT)"
    else:
        sig_badge = f"{YELLOW}{BOLD}{signal}{RESET}"
        sig_simple = str(signal)

    exp_str = f"{expiration_sec} сек"
    bet_val = state.get_bet()

    # Записываем в hud_manual.json информацию об активной сделке
    prev_sig_ts = getattr(state, "last_deal_info", {}).get("signal_ts", 0.0) or time.time()
    state.last_deal_info = {
        "pair": pair,
        "signal": signal,
        "signal_text": sig_simple,
        "expiration_sec": expiration_sec,
        "waiting_outcome": True,
        "bet": bet_val,
        "step": state.cur_step,
        "signal_ts": prev_sig_ts,
        "countdown_sec": 0,
    }
    state.write_hud()

    print("=" * 60)
    print(f"🎬 {BOLD}ОЖИДАНИЕ РЕЗУЛЬТАТА СДЕЛКИ:{RESET}")
    print(f"   📍 {BOLD}Пара:{RESET}       {CYAN}{BOLD}{pair}{RESET}")
    print(f"   🎯 {BOLD}Сигнал:{RESET}     {sig_badge}")
    print(f"   ⏱  {BOLD}Экспирация:{RESET} {YELLOW}{BOLD}{exp_str}{RESET}")
    print(f"   💵 {BOLD}Ставка:{RESET}     {GREEN}{BOLD}${bet_val:.2f}{RESET} (Шаг {state.cur_step}/{state.max_steps})")
    print("-" * 60)
    print(f"   [{GREEN}+{RESET}] WIN     — Сделка зашла в плюс (победа)")
    print(f"   [{RED}-{RESET}] LOSS    — Сделка закрылась в минус (поражение)")
    print(f"   [{YELLOW}0{RESET}] ПРОПУСК — Возврат, ничья или сигнал пропущен")
    print(f"   [{GRAY}q{RESET}] ВЫХОД   — Прервать и вернуться в главное меню")
    print("=" * 60)
    print(f"{BOLD}👉 Введите результат (+, -, 0, q) или нажмите кнопку в Web-панели:{RESET}")
    sys.stdout.flush()

    stdin_closed = False
    while True:
        # 1. Проверяем команду из Web-панели (manual_action.txt)
        web_action = check_manual_action_file()
        if web_action:
            ans = web_action
            print(f"\n👉 [Web-панель] Получен результат: {BOLD}{ans}{RESET}")
            sys.stdout.flush()
        else:
            # 2. Проверяем ввод из терминала (если интерактивный stdin)
            ans = None
            if not stdin_closed and sys.stdin.isatty():
                try:
                    r, _, _ = select.select([sys.stdin], [], [], 0.3)
                    if r:
                        line = sys.stdin.readline()
                        if not line:
                            stdin_closed = True
                        else:
                            ans = line.strip().lower()
                except Exception:
                    stdin_closed = True
            elif not stdin_closed:
                try:
                    r, _, _ = select.select([sys.stdin], [], [], 0.1)
                    if r:
                        line = sys.stdin.readline()
                        if not line:
                            stdin_closed = True
                        elif line.strip():
                            ans = line.strip().lower()
                except Exception:
                    stdin_closed = True

            if ans is None:
                time.sleep(0.2)
                continue

        # Завершаем ожидание результата в HUD
        state.last_deal_info["waiting_outcome"] = False

        if ans in ("+", "1", "w", "win", "плюс"):
            profit, series_reset = state.on_win(payout)
            if series_reset:
                print(f"\n🏆 {GREEN}{BOLD}WIN! +${profit:.2f}{RESET} Серия успешно завершена в ПЛЮС! Сброс к Шагу 1.")
            else:
                print(f"\n✅ {GREEN}WIN! +${profit:.2f}{RESET} Откат на Шаг {state.cur_step} (ставка ${state.get_bet():.2f}, PnL серии: {state.series_pnl:+.2f}$)")
            sys.stdout.flush()
            return "+"

        elif ans in ("-", "2", "l", "loss", "минус"):
            loss, series_failed = state.on_loss()
            if series_failed:
                print(f"\n💀 {RED}{BOLD}LOSS! -${loss:.2f}{RESET} Достигнут лимит {state.max_steps} шагов! Сброс к Шагу 1.")
            else:
                print(f"\n❌ {RED}LOSS! -${loss:.2f}{RESET} Подъем на Шаг {state.cur_step} (следующая ставка ${state.get_bet():.2f}, PnL серии: {state.series_pnl:+.2f}$)")
            sys.stdout.flush()
            return "-"

        elif ans in ("0", "s", "skip", "пропуск", "ничья", "возврат"):
            state.on_skip()
            print(f"\n⚪ {YELLOW}ПРОПУСК / ВОЗВРАТ.{RESET} Ставка остаётся прежней: ${state.get_bet():.2f} (Шаг {state.cur_step})")
            sys.stdout.flush()
            return "0"

        elif ans in ("q", "quit", "exit", "выход"):
            state.write_hud()
            print("\n⏹ Выход в меню")
            sys.stdout.flush()
            return "q"

        else:
            print("⚠️ Неизвестная команда. Введите '+' для WIN, '-' для LOSS, '0' для пропуска или 'q' для выхода.")
            sys.stdout.flush()


# =====================================================================
# [Arena.ai Agent / Выбор дальнейшего действия после анализа]
# RU: Ожидание выбора [r] повторить / [n] другая пара / [q] выход.
# EN: Await choice [r] repeat / [n] next pair / [q] quit with IPC & stdin fallback.
# =====================================================================
def prompt_next_choice(
    prompt_msg: str = f"{BOLD}👉 Выбор ([Enter/r] Повторить / [n] другая пара / [q] выход): {RESET}",
    default: str = "r",
    timeout_sec: Optional[float] = None
) -> str:
    """
    RU: Ожидание выбора действия ([r] повторить / [n] другая пара / [q] выход).
        Сначала проверяет manual_action.txt (команда из Web-панели).
        Делает fallback на input() только если manual_action.txt пуст и stdin интерактивен.
    EN: Await user choice (r = repeat, n = next pair, q = quit).
        Reads manual_action.txt first. Falls back to input() only if file empty and stdin interactive.
    """
    print(prompt_msg, end="", flush=True)

    start_time = time.time()
    stdin_closed = False
    while True:
        # 1. Проверяем команду из Web-панели (manual_action.txt)
        web_action = check_manual_action_file()
        if web_action:
            web_action = web_action.strip().lower()
            if web_action in ("r", "repeat", "повторить", "повтор"):
                print(f"{BOLD}r{RESET} (Повторить анализ)")
                sys.stdout.flush()
                return "r"
            elif web_action in ("n", "next", "другая", "другая пара", "след"):
                print(f"{BOLD}n{RESET} (Выбрать другую пару)")
                sys.stdout.flush()
                return "n"
            elif web_action in ("q", "quit", "exit", "выход"):
                print(f"{BOLD}q{RESET} (Выход в меню)")
                sys.stdout.flush()
                return "q"

        # 2. Fallback на stdin, если доступен интерактивный терминал
        if not stdin_closed and sys.stdin.isatty():
            try:
                r, _, _ = select.select([sys.stdin], [], [], 0.3)
                if r:
                    line = sys.stdin.readline()
                    if not line:  # EOF
                        stdin_closed = True
                    else:
                        ans = line.strip().lower()
                        if not ans:
                            return default
                        if ans in ("r", "repeat", "повтор", "повторить", "1"):
                            return "r"
                        if ans in ("n", "next", "другая", "след", "2"):
                            return "n"
                        if ans in ("q", "quit", "exit", "выход"):
                            return "q"
                        return ans
            except Exception:
                stdin_closed = True
        elif not stdin_closed:
            try:
                r, _, _ = select.select([sys.stdin], [], [], 0.1)
                if r:
                    line = sys.stdin.readline()
                    if not line:
                        stdin_closed = True
                    elif line.strip():
                        ans = line.strip().lower()
                        if ans in ("r", "repeat", "повтор", "повторить", "1"):
                            return "r"
                        if ans in ("n", "next", "другая", "след", "2"):
                            return "n"
                        if ans in ("q", "quit", "exit", "выход"):
                            return "q"
                        return ans
            except Exception:
                stdin_closed = True

        # 3. Проверка таймаута (если задан)
        if timeout_sec is not None and (time.time() - start_time) >= timeout_sec:
            print(f"\n⏳ Таймаут ({timeout_sec}с). Выбор по умолчанию: {default}")
            sys.stdout.flush()
            return default

        time.sleep(0.2)


# =====================================================================
# [Arena.ai Agent / Получение списка пар-кандидатов]
# RU: Сбор пар с проверкой доходности, черного списка и календаря новостей.
# EN: Asset candidate discovery verifying payout cutoffs, blacklists, and news filter.
# =====================================================================
async def get_candidate_pairs(client, state: ManualTraderState) -> List[str]:
    """
    RU: Формирование списка валидных валютных пар для торговли.
    EN: Retrieve filtered list of tradable currency pairs.
    """
    payout_cache = load_payout_cache()
    candidates = []

    # 1. Попытка запроса через API
    try:
        active = await load_currency_pairs(client)
        if active:
            candidates = active
    except Exception as e:
        logger.debug(f"load_currency_pairs: {e}")

    # 2. Fallback на кэши и популярные пары
    if not candidates:
        classic_db = load_stats_file(CLASSIC_STATS)
        sr_cci_db = load_stats_file(SR_CCI_STATS)
        pool = set(classic_db.keys()) | set(sr_cci_db.keys()) | set(DEFAULT_OTC_PAIRS)
        for p in pool:
            norm = normalize_pair(p)
            if norm not in EXOTIC_BLACKLIST:
                candidates.append(norm)

    # 3. Фильтрация и сортировка по доходности и WR
    valid_pairs = []
    for p in candidates:
        if p in EXOTIC_BLACKLIST:
            continue
        pay = payout_cache.get(p)
        if pay is None:
            pay = await check_payout(client, p)
            if pay is not None:
                payout_cache[p] = pay

        if pay is not None and pay >= state.min_payout:
            valid_pairs.append((p, pay))

    save_payout_cache(payout_cache)

    if not valid_pairs:
        # Резервный список гарантированных пар
        return [p for p in DEFAULT_OTC_PAIRS if p not in EXOTIC_BLACKLIST]

    # Сортировка: сначала пары с максимальным историческим WR и payout
    def _rank(item):
        p, pay = item
        wrs = get_pair_winrates(p)
        best_wr = max([w for w, _ in wrs.values()]) if wrs else 50.0
        return (best_wr, pay)

    valid_pairs.sort(key=_rank, reverse=True)
    return [p for p, _ in valid_pairs]


# =====================================================================
# [Arena.ai Agent / Режим 1: Ручной выбор пары]
# RU: Интерактивный анализ выбранной пользователем пары.
# EN: Manual pair evaluation mode analyzing user-selected currency pair.
# =====================================================================
async def mode_manual_pair(client, state: ManualTraderState, initial_pair: Optional[str] = None):
    """RU: Режим ручного анализа одиночной пары. / EN: Manual single-pair analyzer routine."""
    pair = initial_pair

    while True:
        if not pair:
            print("\n" + "=" * 60)
            print("🎯 РУЧНОЙ ВЫБОР ВАЛЮТНОЙ ПАРЫ")
            print("   Введите символ (напр. EURUSD_otc, GBPUSD_otc или eurusd)")
            print("   Или введите 'list' для просмотра пар, 'q' для выхода в меню")
            print("=" * 60)
            if sys.stdin.isatty():
                try:
                    user_input = input("👉 Пара: ").strip()
                except (EOFError, KeyboardInterrupt):
                    break

                if not user_input or user_input.lower() in ("q", "quit", "exit"):
                    break
                if user_input.lower() == "list":
                    cmd_show_pairs_table(state)
                    continue
                pair = normalize_pair(user_input)
            else:
                cand = await get_candidate_pairs(client, state)
                pair = cand[0] if cand else "EURUSD_otc"
                print(f"👉 Выбор пары по умолчанию: {pair}")

        payout = await check_payout(client, pair)
        if payout is None:
            payout = 92.0

        print(f"\n⏳ Анализ {BOLD}{pair}{RESET} [Стратегия: {state.strategy_mode}, Payout: {payout:.0f}%]...")

        # Проверка новости
        is_pause, pause_sec, news_event = check_news_pause()
        if is_pause and is_pause != "STOP":
            print(f"⚠️ {YELLOW}ВНИМАНИЕ: Активна новостная пауза ({pause_sec // 60} мин осталось){RESET}")
            if news_event:
                print(f"   Событие: {news_event.get('title')} ({news_event.get('currency')})")

        # Запуск анализа
        results = await analyze_pair_unified(client, pair, state.cfg, state.strategy_mode)
        print_signal_card(pair, results, state, payout, state.strategy_mode)

        # Проверяем, есть ли сигнал
        has_signal = any(s in ("CALL", "PUT") for s, _, _ in results.values())

        if has_signal:
            sig = extract_active_signal(results, state.strategy_mode)

            # 1. Ждем таймер экспирации (если задан)
            wait_expiration_countdown(state.deal_duration_sec, pair=pair, signal=sig, state=state)

            # 2. Блокирующая пауза до явного указания результата пользователем
            state.last_deal_info = {
                "pair": pair,
                "signal": sig,
                "signal_text": "ВНИЗ (PUT)" if sig == "PUT" else "ВВЕРХ (CALL)",
                "expiration_sec": state.deal_duration_sec,
                "waiting_outcome": True,
                "signal_ts": time.time(),
                "bet": state.get_bet(),
            }
            state.write_hud()
            outcome = prompt_trade_outcome(pair, state, payout, signal=sig, expiration_sec=state.deal_duration_sec)
            if outcome == "q":
                break

            print("\nЧто делать дальше?")
            print(f"   [Enter / r] Повторить анализ на {pair}")
            print(f"   [n] Выбрать другую пару")
            print(f"   [q] Выход в главное меню")
            nxt = prompt_next_choice(f"{BOLD}👉 Выбор ([Enter/r] Повторить / [n] другая пара / [q] выход): {RESET}", default="r")

            if nxt == "r":
                print(f"🔄 Повторяю анализ на {pair}...\n")
                continue
            elif nxt == "n":
                cand_pairs = await get_candidate_pairs(client, state)
                if cand_pairs:
                    if pair in cand_pairs:
                        cur_i = cand_pairs.index(pair)
                        pair = cand_pairs[(cur_i + 1) % len(cand_pairs)]
                    else:
                        pair = cand_pairs[0]
                else:
                    pair = None
                print(f"🔀 Переход к следующей паре: {BOLD}{pair}{RESET}\n")
                continue
            elif nxt == "q":
                break
        else:
            print(f"⏸ {GRAY}Сигнала нет. Выберите действие:{RESET}")
            print(f"   [Enter / r] Перепроверить {pair} на следующей свече")
            print(f"   [n] Выбрать другую пару")
            print(f"   [q] Выход в меню")
            nxt = prompt_next_choice(f"{BOLD}👉 Выбор ([Enter/r] Повторить / [n] другая пара / [q] выход): {RESET}", default="r")

            if nxt == "r":
                print(f"🔄 Перепроверяю {pair}...\n")
                continue
            elif nxt == "n":
                cand_pairs = await get_candidate_pairs(client, state)
                if cand_pairs:
                    if pair in cand_pairs:
                        cur_i = cand_pairs.index(pair)
                        pair = cand_pairs[(cur_i + 1) % len(cand_pairs)]
                    else:
                        pair = cand_pairs[0]
                else:
                    pair = None
                print(f"🔀 Переход к следующей паре: {BOLD}{pair}{RESET}\n")
                continue
            elif nxt == "q":
                break


# =====================================================================
# [Arena.ai Agent / Режим 2: Автоматический перебор пар]
# RU: Авто-сканер: циклический опрос пар до первого подтвержденного сигнала.
# EN: Auto-scanner: cycle through asset candidates until a trade signal appears.
# =====================================================================
async def mode_auto_scanner(client, state: ManualTraderState):
    """
    RU: Автоматический перебор пар. Останавливается при нахождении сигнала
        и ждет ручного исполнения и подтверждения результата пользователем.
    EN: Automated pair rotation scanner. Halts upon signal detection,
        awaits manual user execution, and prompts for trade outcome.
    """
    print("\n" + "=" * 60)
    print("🔄 АВТОМАТИЧЕСКИЙ ПЕРЕБОР ПАР (AUTO-SCANNER)")
    print(f"   Стратегия:    {BOLD}{state.strategy_mode}{RESET}")
    print(f"   Мин. Payout:  {state.min_payout:.0f}%")
    print(f"   Экспирация:   {state.deal_duration_sec} сек")
    print(f"   Ставка:       ${state.get_bet():.2f} (Шаг {state.cur_step}/{state.max_steps})")
    print("   Нажмите Ctrl+C в любой момент для возврата в меню")
    print("=" * 60)

    pairs = await get_candidate_pairs(client, state)
    if not pairs:
        print("❌ Не найдено доступных пар с допустимым payout.")
        return

    print(f"📋 В пуле сканирования: {len(pairs)} пар\n")
    idx = 0
    cycle = 1

    while True:
        if idx >= len(pairs):
            idx = 0
            cycle += 1
            print(f"\n{GRAY}--- Завершён круг {cycle - 1}, начинаю круг {cycle} ---{RESET}\n")
            await asyncio.sleep(2)

        pair = pairs[idx]
        idx += 1

        payout = await check_payout(client, pair)
        if payout is None or payout < state.min_payout:
            continue

        sys.stdout.write(f"\r⏳ [{idx}/{len(pairs)}] {pair} (Pay: {payout:.0f}%) ... сканирование...")
        sys.stdout.flush()

        # Анализ
        results = await analyze_pair_unified(client, pair, state.cfg, state.strategy_mode)
        has_signal = any(s in ("CALL", "PUT") for s, _, _ in results.values())

        if has_signal:
            sys.stdout.write("\r" + " " * 70 + "\r")
            # Сигнал найден! Выводим полную карточку
            print_signal_card(pair, results, state, payout, state.strategy_mode)

            sig = extract_active_signal(results, state.strategy_mode)

            # 1. Запуск обратного отсчета экспирации (1м, 2м, 3м или сколько задано)
            wait_expiration_countdown(state.deal_duration_sec, pair=pair, signal=sig, state=state)

            # 2. Пауза до явного указания результата сделки
            state.last_deal_info = {
                "pair": pair,
                "signal": sig,
                "signal_text": "ВНИЗ (PUT)" if sig == "PUT" else "ВВЕРХ (CALL)",
                "expiration_sec": state.deal_duration_sec,
                "waiting_outcome": True,
                "signal_ts": time.time(),
                "bet": state.get_bet(),
            }
            state.write_hud()
            outcome = prompt_trade_outcome(pair, state, payout, signal=sig, expiration_sec=state.deal_duration_sec)
            if outcome == "q":
                break

            # Ротация пар после сделки:
            # - Если WIN: предлагаем остаться на этой паре или продолжить перебор
            # - Если LOSS: автоматически переходим к следующей паре (ротация!)
            if outcome == "+":
                print("\nСерия выиграла!")
                print(f"   [Enter / n] Продолжить автоперебор (следующая пара)")
                print(f"   [r] Повторить анализ на {pair}")
                print(f"   [q] Выход в главное меню")
                ans = prompt_next_choice(f"{BOLD}👉 Выбор ([Enter/n] Следующая пара / [r] Повторить / [q] Выход): {RESET}", default="n", timeout_sec=60)
                if ans == "r":
                    idx -= 1  # остаемся на этой же паре
                    print(f"🔄 Повтор анализа на текущей паре: {pair}\n")
                elif ans == "q":
                    break
                else:
                    print("🔀 Переход к следующей паре сканирования...\n")
            elif outcome == "-":
                print(f"🔄 Ротация: перехожу к следующей паре (Шаг лестницы: {state.cur_step}, ставка ${state.get_bet():.2f})...\n")
                await asyncio.sleep(1)
            elif outcome == "0":
                print("Пропуск / возврат. Продолжаю перебор пар...\n")
                await asyncio.sleep(1)
        else:
            # Краткое уведомление при отсутствии сигнала
            reason = "NO_SIGNAL"
            for _, (_, _, r) in results.items():
                if r:
                    reason = r
                    break
            sys.stdout.write(f"\r   [{idx}/{len(pairs)}] {pair:<16} — {GRAY}{reason:<15}{RESET}")
            sys.stdout.flush()
            await asyncio.sleep(1)


# =====================================================================
# [DeepSeek / Исходный код + Arena.ai Agent: Список пар]
# RU: Вывод таблицы лидеров по доходности и винрейту всех стратегий.
# EN: Render top asset rankings table across winrates and payout rates.
# =====================================================================
def cmd_show_pairs_table(state: ManualTraderState):
    """RU: Вывод сводной таблицы пар с рекомендациями. / EN: Output formatted pair ranking table."""
    classic_db = load_stats_file(CLASSIC_STATS)
    sr_cci_db = load_stats_file(SR_CCI_STATS)
    flip_db = load_stats_file(FLIP_CORE_STATS)
    payout_cache = load_payout_cache()

    all_pairs = sorted(list(set(classic_db.keys()) | set(sr_cci_db.keys()) | set(flip_db.keys()) | set(DEFAULT_OTC_PAIRS)))

    W = 76
    top = "╔" + "═" * (W + 2) + "╗"
    sep = "╠" + "═" * (W + 2) + "╣"
    bot = "╚" + "═" * (W + 2) + "╝"

    print("\n" + top)
    print(line_box(f"{BOLD}{CYAN}📊 МОНИТОР ВАЛЮТНЫХ ПАР (WINRATE & PAYOUT){RESET}", W))
    print(sep)
    header = f"{'ПАРА':<16} {'Payout':<8} {'Classic':<10} {'SR_CCI':<10} {'FlipCore':<10} {'Статус':<14}"
    print(line_box(header, W))
    print(line_box("-" * W, W))

    def _fmt_wr(wr):
        if wr is None:
            return f"{'—':<10}"
        col = GREEN if wr >= 52 else (YELLOW if wr >= 50 else RED)
        return f"{col}{wr:5.1f}%{RESET}    "

    count = 0
    for p in all_pairs:
        if p in EXOTIC_BLACKLIST:
            continue
        c_wr = classic_db.get(p, {}).get("winrate")
        s_wr = sr_cci_db.get(p, {}).get("winrate")
        f_wr = flip_db.get(p, {}).get("series_winrate") or flip_db.get(p, {}).get("winrate")
        pay = payout_cache.get(p)
        pay_str = f"{pay:.0f}%" if pay else "—"

        status = "OK"
        if (c_wr or 0) >= 52 and (s_wr or 0) >= 52:
            status = "⭐⭐ ТОП"
        elif (s_wr or 0) >= 52:
            status = "⭐ SR_CCI"
        elif (c_wr or 0) >= 52:
            status = "⭐ Classic"

        row = f"{p:<16} {pay_str:<8} {_fmt_wr(c_wr)}{_fmt_wr(s_wr)}{_fmt_wr(f_wr)}{status:<14}"
        print(line_box(row, W))
        count += 1
        if count >= 25:
            break

    print(bot + "\n")


# =====================================================================
# [Arena.ai Agent / Меню настроек параметров]
# RU: Интерактивная настройка стратегии, времени экспирации и параметров лестницы.
# EN: Interactive settings menu for strategy mode, expiration, and bet progression.
# =====================================================================
def settings_menu(state: ManualTraderState):
    """RU: Меню пользовательских настроек. / EN: Manual settings configuration menu."""
    while True:
        print("\n" + "=" * 60)
        print("⚙️  НАСТРОЙКИ РУЧНОГО АНАЛИЗАТОРА")
        print("=" * 60)
        print(f"1. Активная стратегия:      {BOLD}{state.strategy_mode}{RESET} (SR_CCI / Classic / FlipCore / ALL)")
        print(f"2. Время экспирации сделки: {BOLD}{state.deal_duration_sec} сек{RESET} ({state.deal_duration_sec//60}м {state.deal_duration_sec%60}с)")
        print(f"3. Базовая ставка (Шаг 1):  {BOLD}${state.start_bet:.2f}{RESET}")
        print(f"4. Режим мани-менеджмента:  {BOLD}{state.get_bet_mode_label()}{RESET}")
        print(f"5. Коэффициент умножения:   {BOLD}x{state.multiplier:.2f}{RESET}")
        print(f"6. Максимум шагов в серии:  {BOLD}{state.max_steps} шагов{RESET}")
        print(f"7. Минимальный Payout пар:  {BOLD}{state.min_payout:.0f}%{RESET}")
        print(f"8. Сбросить текущую серию в Шаг 1 (текущий шаг: {state.cur_step})")
        print("b. Назад в главное меню")
        print("=" * 60)

        try:
            choice = input("👉 Выберите пункт: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            break

        if choice == "1":
            print("\nВыберите стратегию:")
            print("  [1] SR_CCI   (BinoView клон, S/R зоны + CCI разворот) — РЕКОМЕНДУЕТСЯ")
            print("  [2] Classic  (Мульти-ТФ 1м+5м+15м, EMA, RSI, ATR, S/R)")
            print("  [3] FlipCore (UT Bot Wilder ATR трейлинг-стоп линия)")
            print("  [4] ALL      (Мульти-анализ: расчет всех стратегий сразу)")
            s_c = input("👉 Выбор: ").strip()
            if s_c == "1":
                state.strategy_mode = "SR_CCI"
            elif s_c == "2":
                state.strategy_mode = "Classic"
            elif s_c == "3":
                state.strategy_mode = "FlipCore"
            elif s_c == "4":
                state.strategy_mode = "ALL"
            CFG["strategy_mode"] = state.strategy_mode
            save_config()
            print(f"✅ Стратегия изменена на: {state.strategy_mode}")

        elif choice == "2":
            print("\nВыберите время экспирации для ручной сделки:")
            print("  [1] 1 минута  (60 сек)")
            print("  [2] 2 минуты  (120 сек)")
            print("  [3] 3 минуты  (180 сек)")
            print("  [4] Ввести произвольное число секунд")
            e_c = input("👉 Выбор: ").strip()
            if e_c == "1":
                state.deal_duration_sec = 60
            elif e_c == "2":
                state.deal_duration_sec = 120
            elif e_c == "3":
                state.deal_duration_sec = 180
            elif e_c == "4":
                try:
                    sec_val = int(input("Секунды (например 90): ").strip())
                    if sec_val > 0:
                        state.deal_duration_sec = sec_val
                except ValueError:
                    print("❌ Некорректное число.")
            CFG["manual_deal_duration_sec"] = state.deal_duration_sec
            save_config()
            print(f"✅ Время экспирации установлено: {state.deal_duration_sec} сек")

        elif choice == "3":
            try:
                b_val = float(input("Базовая ставка в $ (напр. 1.0): ").strip())
                if b_val > 0:
                    state.start_bet = b_val
                    state.cur_bet = state.get_bet()
                    CFG["geometric_start_bet"] = state.start_bet
                    save_config()
                    print(f"✅ Базовая ставка: ${state.start_bet:.2f}")
            except ValueError:
                print("❌ Некорректное число.")

        elif choice == "4":
            print("\nВыберите режим мани-менеджмента (ставок):")
            print("  [1] Догон на компенсацию (адаптивная лестница, откат на шаг назад при WIN)")
            print("  [2] Мартингейл (умножение на коэффициент, сброс в шаг 1 при любом WIN)")
            print("  [3] Фикса (фиксированная ставка, без догона)")
            m_c = input("👉 Выбор: ").strip()
            if m_c == "1":
                state.bet_mode = "compensation"
                state.multiplier = float(CFG.get("adaptive_multiplier", 1.3))
                state.max_steps = int(CFG.get("adaptive_max_steps", 13))
                CFG["bet_mode"] = "compensation"
                CFG["money_management_mode"] = "compensation"
                CFG["adaptive_martingale"] = True
            elif m_c == "2":
                state.bet_mode = "martingale"
                state.multiplier = float(CFG.get("martingale_multiplier", 2.0))
                state.max_steps = int(CFG.get("martingale_steps_count", 5))
                CFG["bet_mode"] = "martingale"
                CFG["money_management_mode"] = "martingale"
                CFG["adaptive_martingale"] = False
            elif m_c == "3":
                state.bet_mode = "flat"
                state.multiplier = 1.0
                state.max_steps = 1
                CFG["bet_mode"] = "flat"
                CFG["money_management_mode"] = "flat"
                CFG["adaptive_martingale"] = False

            state.adaptive_enabled = (state.bet_mode != "flat")
            state.cur_step = 1
            state.cur_bet = state.get_bet()
            state.write_hud()
            save_config()
            print(f"✅ Режим ставок изменен на: {state.get_bet_mode_label()}")

        elif choice == "5":
            if state.bet_mode == "flat":
                print("⚠️ В режиме 'Фикса' ставка постоянна (коэффициент не используется).")
            else:
                try:
                    m_val = float(input("Коэффициент умножения шага (напр. 1.3 или 2.0): ").strip())
                    if m_val >= 1.0:
                        state.multiplier = m_val
                        state.cur_bet = state.get_bet()
                        if state.bet_mode == "compensation":
                            CFG["adaptive_multiplier"] = m_val
                        elif state.bet_mode == "martingale":
                            CFG["martingale_multiplier"] = m_val
                        save_config()
                        state.write_hud()
                        print(f"✅ Коэффициент умножения: x{state.multiplier:.2f}")
                except ValueError:
                    print("❌ Некорректное число.")

        elif choice == "6":
            if state.bet_mode == "flat":
                print("⚠️ В режиме 'Фикса' ставка всегда делается одним шагом (1 шаг).")
            else:
                try:
                    s_val = int(input("Максимум шагов в серии (напр. 5, 8, 13): ").strip())
                    if s_val >= 1:
                        state.max_steps = s_val
                        if state.bet_mode == "compensation":
                            CFG["adaptive_max_steps"] = s_val
                        elif state.bet_mode == "martingale":
                            CFG["martingale_steps_count"] = s_val
                        save_config()
                        state.write_hud()
                        print(f"✅ Максимум шагов: {state.max_steps}")
                except ValueError:
                    print("❌ Некорректное число.")

        elif choice == "7":
            try:
                p_val = float(input("Минимальный payout в % (напр. 85): ").strip())
                if 50 <= p_val <= 100:
                    state.min_payout = p_val
                    CFG["payout_min_otc"] = state.min_payout
                    save_config()
                    print(f"✅ Мин. payout: {state.min_payout:.0f}%")
            except ValueError:
                print("❌ Некорректное число.")

        elif choice == "8":
            state.reset_series()
            print("✅ Серия сброшена к Шагу 1.")

        elif choice in ("b", "q", "exit", "назад"):
            break


# =====================================================================
# [Arena.ai Agent / Главное интерактивное меню]
# RU: Запуск интерактивного дашборда и маршрутизация по режимам.
# EN: Main interactive dashboard router launching selected modes.
# =====================================================================
async def main_interactive(ssid: str, cfg: dict):
    """RU: Главное меню приложения. / EN: Master application interactive CLI menu."""
    state = ManualTraderState(cfg)

    # Проверка запущенного бота и предупреждение
    pg = subprocess.run(["pgrep", "-f", "analyzer_bot.py"], capture_output=True, text=True)
    if pg.stdout.strip():
        pids = ", ".join(pg.stdout.strip().split())
        print(f"\n{YELLOW}⚠️ ВНИМАНИЕ: Обнаружен запущенный процесс бота analyzer_bot.py (PID: {pids}).{RESET}")
        print(f"{GRAY}   Рекомендуется остановить его ('python control.py stop'), чтобы избежать конфликта сессий.{RESET}\n")

    print(f"⏳ Подключение к PocketOption...")
    async with PocketOptionAsync(ssid=ssid) as client:
        # Получение стартового баланса
        try:
            bal = float(await client.balance())
            state.start_balance = state.current_balance = bal
            print(f"✅ Успешное подключение! Баланс: {GREEN}${bal:.2f}{RESET}")
        except Exception as e:
            print(f"⚠️ Не удалось прочесть баланс: {e}")

        state.write_hud()

        while True:
            # Обновление баланса
            try:
                bal = float(await client.balance())
                if bal > 0:
                    state.current_balance = bal
            except Exception:
                pass

            pnl = state.current_balance - state.start_balance if state.start_balance > 0 else 0.0
            pnl_col = GREEN if pnl > 0 else (RED if pnl < 0 else GRAY)

            W = 58
            top = "╔" + "═" * (W + 2) + "╗"
            sep = "╠" + "═" * (W + 2) + "╣"
            bot = "╚" + "═" * (W + 2) + "╝"

            print("\n" + top)
            print(line_box(f"{BOLD}{CYAN}🎯 POCKET OPTION — РУЧНОЙ АНАЛИЗАТОР (M1){RESET}", W))
            print(sep)
            print(line_box(f"Стратегия:       {BOLD}{WHITE}{state.strategy_mode}{RESET}", W))
            print(line_box(f"Экспирация:      {YELLOW}{state.deal_duration_sec} сек ({state.deal_duration_sec//60}м){RESET} [выбор 1м/2м/3м]", W))
            print(line_box(f"Ставка:          {GREEN}${state.get_bet():.2f}{RESET} (Шаг {state.cur_step}/{state.max_steps}, {state.get_bet_mode_label()})", W))
            if state.series_pnl != 0.0:
                print(line_box(f"PnL серии:       {state.series_pnl:+.2f}$", W))
            print(line_box(f"Баланс:          ${state.current_balance:.2f}  |  PnL: {pnl_col}{pnl:+.2f}${RESET}", W))
            print(line_box(f"Сделки:          ✅ {state.wins}  /  ❌ {state.losses}  /  ⚪ {state.skips}", W))
            print(sep)
            print(line_box(f"{BOLD}[1] 🔄 Автоматический перебор пар (Auto-Scanner){RESET}", W))
            print(line_box(f"{BOLD}[2] 🎯 Ручной выбор пары (Manual Pair){RESET}", W))
            print(line_box(f"{BOLD}[3] 📊 Список пар (Топ по Winrate и Payout){RESET}", W))
            print(line_box(f"{BOLD}[4] ⚙️  Настройки (Стратегия, Экспирация, Ставки){RESET}", W))
            print(line_box(f"{BOLD}[q] ⏹  Выход{RESET}", W))
            print(bot)

            try:
                cmd = input("👉 Выберите действие (1-4, q): ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\n⏹ Выход")
                break

            if cmd == "1":
                await mode_auto_scanner(client, state)
            elif cmd == "2":
                await mode_manual_pair(client, state)
            elif cmd == "3":
                cmd_show_pairs_table(state)
            elif cmd == "4":
                settings_menu(state)
            elif cmd in ("q", "quit", "exit"):
                print("\n⏹ Завершение работы")
                break


# =====================================================================
# [DeepSeek / Исходный код + Arena.ai Agent: Точка входа]
# RU: Разбор CLI аргументов и запуск скрипта.
# EN: Command-line arguments parser and application execution entrypoint.
# =====================================================================
async def main():
    cfg = load_cfg()

    # CLI флаги
    if len(sys.argv) > 1:
        arg1 = sys.argv[1].strip().lower()

        if arg1 == "--list":
            state = ManualTraderState(cfg)
            cmd_show_pairs_table(state)
            sys.exit(0)

    ssid = load_ssid()
    if not ssid:
        print("❌ SSID не найден! Установите переменную PO_SSID или запишите ключ в ~/.po_ssid")
        sys.exit(1)

    if len(sys.argv) > 1:
        arg1 = sys.argv[1].strip().lower()

        if arg1 == "--auto":
            state = ManualTraderState(cfg)
            async with PocketOptionAsync(ssid=ssid) as client:
                await mode_auto_scanner(client, state)
            sys.exit(0)

        if arg1 == "--top":
            state = ManualTraderState(cfg)
            n = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 5
            print(f"📊 Сканирование топ-{n} пар...")
            async with PocketOptionAsync(ssid=ssid) as client:
                pairs = await get_candidate_pairs(client, state)
                for p in pairs[:n]:
                    results = await analyze_pair_unified(client, p, cfg, state.strategy_mode)
                    print_signal_card(p, results, state, 92.0, state.strategy_mode)
            sys.exit(0)

        # Если передано имя пары напрямую (например: python analyzer_manual.py EURUSD_otc)
        if not arg1.startswith("-"):
            pair = normalize_pair(arg1)
            state = ManualTraderState(cfg)
            async with PocketOptionAsync(ssid=ssid) as client:
                await mode_manual_pair(client, state, initial_pair=pair)
            sys.exit(0)

    # Без аргументов — интерактивный режим
    await main_interactive(ssid, cfg)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n⏹ Программа остановлена.")
