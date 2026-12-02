# -*- coding: utf-8 -*-
"""
candles.py: Извлечение полей свечей (dict, tuple, list, object).
Robust candle field extractors supporting diverse container representations.

[Arena.ai Agent / Рефакторинг]:
  - RU: Добавлены двуязычные комментарии к вспомогательным функциям свечей.
  - EN: Added bilingual block comments for candle extraction helpers.
[DeepSeek / Исходный код: PATCH_099]:
  - RU: Универсальный парсер полей свечи candle_field (open, high, low, close, time).
  - EN: Universal candle field accessor handling dicts, tuples, objects, and legacy indices.
"""


# =====================================================================
# [DeepSeek / Исходный код: PATCH_099]
# RU: Универсальное извлечение поля из свечи произвольной структуры.
# EN: Universal extractor for candle fields across dictionaries, tuples, and objects.
# =====================================================================
def candle_field(c, field: str):
    """RU: Извлекает поле из свечи. / EN: Extract named field from candle object."""
    if isinstance(c, dict):
        return c[field]
    if hasattr(c, field):
        return getattr(c, field)
    if isinstance(c, tuple) and len(c) == 2 and isinstance(c[1], dict):
        return c[1][field]
    idx_map = {
        "timestamp": 0, "time": 0, "open": 1, "high": 2,
        "low": 3, "close": 4, "volume": 5
    }
    if isinstance(c, (tuple, list)) and field in idx_map:
        return c[idx_map[field]]
    raise ValueError(f"Не могу извлечь '{field}' из свечи: {c}")


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Быстрые геттеры основных цен свечи (close, open, high, low, time).
# EN: Shortcut getters for primary candle prices (close, open, high, low, time).
# =====================================================================
def get_close(c): return candle_field(c, "close")
def get_open(c): return candle_field(c, "open")
def get_high(c): return candle_field(c, "high")
def get_low(c): return candle_field(c, "low")


from datetime import datetime, timezone
from typing import Optional


def parse_candle_timestamp(ts) -> Optional[datetime]:
    """
    RU: Универсальный парсер метки времени свечи (UNIX секунды, миллисекунды, ISO-8601).
    Возвращает datetime с таймзоной UTC или None.
    EN: Universal candle timestamp parser (UNIX seconds, ms, or ISO-8601 string).
    Returns UTC-aware datetime or None.
    """
    if ts is None or ts == "":
        return None
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts
    if isinstance(ts, (int, float)):
        val = float(ts)
        if val > 1e11:
            val /= 1000.0
        return datetime.fromtimestamp(val, tz=timezone.utc)
    ts_str = str(ts).strip()
    try:
        val = float(ts_str)
        if val > 1e11:
            val /= 1000.0
        return datetime.fromtimestamp(val, tz=timezone.utc)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        pass
    return None


def get_time(c):
    try:
        return candle_field(c, "time")
    except (KeyError, ValueError):
        return candle_field(c, "timestamp")

