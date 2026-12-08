# -*- coding: utf-8 -*-
"""
news_filter.py: Загрузка экономического календаря и фильтрация новостных пауз.
Economic news calendar fetching from TradingView and pre/post news trading pause evaluator.

[Arena.ai Agent / Рефакторинг]:
  - RU: Выделение календаря и фильтра новостей в независимый модуль.
  - EN: Modular extraction of economic calendar loading and news pause filters.
[DeepSeek / Исходный код]:
  - RU: Интеграция с API TradingView, парсинг ISO дат, логика важности и валют.
  - EN: TradingView calendar API integration, ISO timestamp parsing, importance thresholds.
"""
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from config_manager import CFG, logger

try:
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util import Retry
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

# =====================================================================
# [DeepSeek / Исходный код]
# RU: Локальный кэш новостей и отметка времени последнего обновления.
# EN: In-memory news events cache and last refresh timestamp.
# =====================================================================
NEWS_CACHE = []
NEWS_LAST_LOAD = 0.0


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Запрос календаря экономических событий через TradingView REST API.
# EN: Fetch upcoming economic events calendar from TradingView REST API.
# =====================================================================

# =====================================================================
# [Fix] Безопасная сессия с повторными попытками для сетевых запросов
# =====================================================================
def get_session_with_retries():
    if not REQUESTS_AVAILABLE:
        return None
    session = requests.Session()
    retry_strategy = Retry(
        total=5,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=['GET']
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session

def fetch_news_calendar() -> list:
    if not REQUESTS_AVAILABLE:
        logger.warning("⚠️ requests не установлен — новости недоступны")
        return []

    try:
        now = datetime.now(timezone.utc)
        from_date = now.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        to_date = (now + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

        url = "https://economic-calendar.tradingview.com/events"
        headers = {
            "Origin": "https://www.tradingview.com",
            "User-Agent": "Mozilla/5.0",
        }
        params = {
            "from": from_date,
            "to": to_date,
        }

        session = get_session_with_retries()
        r = session.get(url, headers=headers, params=params, timeout=15)
        if r.status_code != 200:
            logger.warning(f"⚠️ TradingView API: HTTP {r.status_code}")
            return []

        data = r.json()
        events = data.get("result", [])
        logger.info(f"📰 Загружено {len(events)} новостей с TradingView")
        return events
    except Exception as e:
        logger.error(f"❌ Ошибка загрузки новостей: {e}")
        return []


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Проверка нахождения текущего времени в окне новости (pre_pause / post_pause).
# EN: Check whether current time falls within active news event pause window.
# =====================================================================
def check_news_pause() -> Tuple[bool, int, Optional[dict]]:
    global NEWS_CACHE, NEWS_LAST_LOAD

    if not CFG.get("news_enabled", False):
        return False, 0, None

    refresh_sec = CFG.get("news_refresh_hours", 4) * 3600
    if time.time() - NEWS_LAST_LOAD > refresh_sec or not NEWS_CACHE:
        NEWS_CACHE = fetch_news_calendar()
        NEWS_LAST_LOAD = time.time()

        if not NEWS_CACHE and CFG.get("news_fallback_stop", True):
            logger.error("❌ Календарь новостей не загружен — СТОП")
            return "STOP", 0, None

    importance_min = CFG.get("news_importance_min", 2)
    pre_pause = CFG.get("news_pre_pause_min", 10) * 60
    post_pause = CFG.get("news_post_pause_min", 20) * 60
    allowed_currencies = CFG.get("news_currencies", ["USD", "EUR", "GBP", "JPY"])

    now = time.time()

    for event in NEWS_CACHE:
        importance = event.get("importance", 0)
        if importance < importance_min:
            continue

        currency = event.get("currency", "")
        if currency not in allowed_currencies:
            continue

        try:
            event_time_str = event.get("date", "")
            event_time = datetime.fromisoformat(
                event_time_str.replace("Z", "+00:00")
            ).timestamp()
        except Exception:
            continue

        if event_time - pre_pause <= now <= event_time + post_pause:
            wait_sec = int(event_time + post_pause - now)
            title = event.get("title", "?")
            logger.warning(f"📰 НОВОСТЬ: {title} ({currency}) — пауза {wait_sec} сек")
            return True, wait_sec, event

    return False, 0, None
