# Стратегия Flip Core EV+ (Smart Filters & Re-Entry)

[English](FLIP_CORE.en.md) | [Русский](FLIP_CORE.md)

**Flip Core EV+** — это количественная алгоритмическая торговая система для брокера PocketOption, основанная на динамической линии трейлинг-стопа **UT Bot (Wilder ATR)** с математическим подтверждением положительного математического ожидания (**EV+**), 11 умными фильтрами фильтрации шума и механикой добора по тренду (**Re-Entry Pullback**).

---

## 1. Базовый математический алгоритм

### 1.1 Расчет динамического скользящего стопа UT Bot
1. **Истинный диапазон (True Range)**:
   $$TR_i = \max\Big(High_i - Low_i, |High_i - Close_{i-1}|, |Low_i - Close_{i-1}|\Big)$$
2. **Сглаженный ATR по методу Уайлдера (Wilder's Smoothing)**:
   $$ATR_i = \frac{ATR_{i-1} \times (\text{period} - 1) + TR_i}{\text{period}}$$
   *(По умолчанию `period = 14`, `mult = 1.0`)*.
3. **Динамический стоп-уровень (Loss)**:
   $$Loss_i = ATR_i \times \text{mult}$$
4. **Траектория трейлинг-стопа ($TS_i$)**:
   - Если $Close_i > TS_{i-1}$ и $Close_{i-1} > TS_{i-1}$: $TS_i = \max(TS_{i-1}, Close_i - Loss_i)$
   - Если $Close_i < TS_{i-1}$ и $Close_{i-1} < TS_{i-1}$: $TS_i = \min(TS_{i-1}, Close_i + Loss_i)$
   - При смене тренда вверх: $TS_i = Close_i - Loss_i$
   - При смене тренда вниз: $TS_i = Close_i + Loss_i$

### 1.2 Точки первичного разворота (Flip Crossover)
- **Сигнал CALL (ВВЕРХ)**:
  $$Close_{i-1} < TS_{i-1} \quad \text{и} \quad Close_i > TS_i$$
- **Сигнал PUT (ВНИЗ)**:
  $$Close_{i-1} > TS_{i-1} \quad \text{и} \quad Close_i < TS_i$$

---

## 2. 11 умных фильтров качества (Noise Reduction)

В стандартном виде индикатор UT Bot в периоды боковика («пилы») генерирует ложные перевороты. Модуль **Flip Core EV+** устраняет шум 11 многоуровневыми фильтрами:

### 1. Фильтр наклона линии UT (`flip_core_use_slope_filter`)
- Для `CALL`: $TS_i > TS_{i - L}$ (линия стопа обязана расти).
- Для `PUT`: $TS_i < TS_{i - L}$ (линия стопа обязана снижаться).
- Глубина проверки: `flip_core_slope_bars = 1` или `2`. Отсекает ложные развороты против локального тренда.

### 2. Фильтр минимального тела свечи (`flip_core_use_min_body_filter`)
- Размер тела свечи на сигнальном баре:
  $$|Close_i - Open_i| \ge \text{min\_body\_atr} \times ATR_i \quad (\text{дефолт } 0.15 \times ATR)$$
- Исключает свечи-доджи и развороты при отсутствии объема участников.

### 3. Фильтр анти-спайк / анти-шок (`flip_core_use_shock_filter`)
- Проверка истинного диапазона свечи:
  $$TR_i \le \text{shock\_mult} \times ATR_i \quad (\text{дефолт } 2.0 \times ATR)$$
- Блокирует открытие сделки на гигантских аномальных спайках и новостных импульсах, за которыми следует резкий обратный откат.

### 4. Анти-чоп кластер (`flip_core_use_anti_chop`)
- Анализирует историю последних `flip_core_chop_lookback = 5` баров.
- Если за это окно уже был противоположный сигнал (серия `CALL` $\to$ `PUT` $\to$ `CALL`), сигнал блокируется. Устраняет потери в узком флэте.

### 5. Волатильностный коридор (`flip_core_use_vol_corridor`)
- Отношение текущего $ATR$ к его скользящему среднему:
  $$R_{vol} = \frac{ATR_i}{SMA(ATR, 20)}$$
- Диапазон допустимой торговли: $0.7 \le R_{vol} \le 1.6$.
- Блокирует торговлю в мертвом штиле и в моменты хаотической турбулентности.

### 6. Фильтр тренда EMA (`flip_core_use_ema_trend`)
- Контроль долгосрочного тренда $EMA(50)$ на рабочем ТФ.
- Режимы:
  - `"both"`: цена выше EMA и EMA направлена вверх (для CALL);
  - `"priceAbove"`: только положение цены относительно EMA;
  - `"slope"`: только наклон линии EMA.

### 7. Фильтр старшего таймфрейма HTF (`flip_core_use_htf_trend`)
- Синхронизация с 5-минутными или 15-минутными свечами (`flip_core_htf_tf = 300` сек).
- Запрещает вход против доминирующей тенденции старшего таймфрейма.

### 8. Кулдаун между сигналами (`flip_core_reentry_gap_bars`)
- Минимальное расстояние между сделками в одном направлении $\ge 2$ баров.

### 9. Зона стохастика (`use_stoch_zone`)
- Индикатор $Stochastic(14)$ должен находиться в рабочем диапазоне $[20, 80]$.
- Исключает вход в позиции на экстремальном истощении движения.

### 10. Механика Re-Entry (добор на откате)
- **Режимы работы (`flip_core_signal_mode`)**:
  - `"flipOnly"` — классические первичные сигналы разворота;
  - `"flip+reentry"` — первичный разворот + безопасный добор по тренду;
  - `"reentryOnly"` — торговля исключительно на подтвержденных откатах.
- **Условия Re-Entry**:
  1. Тренд уже активен (после предыдущего валидного Flip);
  2. Цена скорректировалась к линии UT на расстояние от $0.1 \times ATR$ до $0.5 \times ATR$;
  3. Текущая свеча подтверждает отскок в сторону тренда (бычья для CALL, медвежья для PUT);
  4. Лимит стек-ордеров в одном тренде не превышен (`flip_core_reentry_max_stack = 3`).

### 11. Аналитический модуль математического ожидания EV+
- **Безубыточный винрейт**:
  $$BE\_WR = \frac{100\%}{1 + \text{Payout}}$$
  *(При выплате 92%: $BE\_WR = 52.08\%$. При выплате 85%: $BE\_WR = 54.05\%$)*.
- **Математическое ожидание на 1 сделку ($EV\%$)**:
  $$EV\% = \Big[WR \times \frac{\text{Payout}}{100} - (100 - WR) \times 1.0\Big]\%$$
- Бот и советник отображают $EV\%$ и $BE\_WR$ прямо в терминале перед входом.

---

## 3. Конфигурация в `config.json`

Параметры стратегии настраиваются через интерактивное меню (Категория `[7]`) или напрямую в `config.json`:

```json
{
  "strategy_mode": "FlipCore",
  "flip_core_atr_period": 14,
  "flip_core_atr_mult": 1.0,
  "flip_core_signal_mode": "flipOnly",
  "flip_core_use_slope_filter": true,
  "flip_core_slope_bars": 1,
  "flip_core_use_min_body_filter": true,
  "flip_core_min_body_atr": 0.15,
  "flip_core_use_shock_filter": true,
  "flip_core_shock_mult": 2.0,
  "flip_core_use_anti_chop": true,
  "flip_core_chop_lookback": 5,
  "flip_core_use_vol_corridor": false,
  "flip_core_vol_low": 0.7,
  "flip_core_vol_high": 1.6,
  "flip_core_use_ema_trend": false,
  "flip_core_ema_len": 50,
  "flip_core_ema_mode": "both",
  "flip_core_use_htf_trend": false,
  "flip_core_htf_tf": 300,
  "flip_core_htf_ema_len": 50,
  "flip_core_reentry_gap_bars": 2,
  "flip_core_reentry_max_stack": 3,
  "flip_core_reentry_min_dist_atr": 0.1,
  "flip_core_reentry_max_dist_atr": 0.5
}
```

---

## 4. Запуск и использование

### Ручной советник (Manual Adviser)
```bash
# Интерактивное меню советника с выбором FlipCore:
python analyzer_manual.py

# Автосканер всех пар по стратегии FlipCore:
python analyzer_manual.py --auto

# Анализ конкретной пары:
python analyzer_manual.py EURUSD_otc
```

### Автоматический торговый бот
```bash
# Автоторговля по стратегии:
python analyzer_bot.py
```
*(При выборе режима FlipCore бот автоматически сканирует пары и совершает сделки с математическим фильтром качества).*
