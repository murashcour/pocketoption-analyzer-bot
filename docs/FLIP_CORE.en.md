# Flip Core EV+ Strategy (Smart Filters & Re-Entry)

[English](FLIP_CORE.en.md) | [Русский](FLIP_CORE.md)

**Flip Core EV+** is a quantitative algorithmic trading engine for PocketOption binary options, powered by the **UT Bot (Wilder ATR)** dynamic trailing stop line, verified with positive mathematical expectation (**EV+**), 11 smart noise-reduction filters, and trend continuation pullbacks (**Re-Entry Pullback**).

---

## 1. Mathematical Foundation

### 1.1 UT Bot Wilder ATR Trailing Stop Line
1. **True Range**:
   $$TR_i = \max\Big(High_i - Low_i, |High_i - Close_{i-1}|, |Low_i - Close_{i-1}|\Big)$$
2. **Wilder's Smoothed ATR**:
   $$ATR_i = \frac{ATR_{i-1} \times (\text{period} - 1) + TR_i}{\text{period}}$$
   *(Default: `period = 14`, `mult = 1.0`)*.
3. **Dynamic Trailing Loss Buffer**:
   $$Loss_i = ATR_i \times \text{mult}$$
4. **Trailing Stop Path ($TS_i$)**:
   - If $Close_i > TS_{i-1}$ and $Close_{i-1} > TS_{i-1}$: $TS_i = \max(TS_{i-1}, Close_i - Loss_i)$
   - If $Close_i < TS_{i-1}$ and $Close_{i-1} < TS_{i-1}$: $TS_i = \min(TS_{i-1}, Close_i + Loss_i)$
   - Bullish flip: $TS_i = Close_i - Loss_i$
   - Bearish flip: $TS_i = Close_i + Loss_i$

### 1.2 Primary Flip Crossover Signals
- **CALL Signal (BUY / UP)**:
  $$Close_{i-1} < TS_{i-1} \quad \text{and} \quad Close_i > TS_i$$
- **PUT Signal (SELL / DOWN)**:
  $$Close_{i-1} > TS_{i-1} \quad \text{and} \quad Close_i < TS_i$$

---

## 2. 11 Smart Noise Reduction Filters

Raw UT Bot signals can suffer from whip-sawing in range-bound markets. The **Flip Core EV+** engine applies 11 quantitative filters:

### 1. UT Line Slope Filter (`flip_core_use_slope_filter`)
- For `CALL`: $TS_i > TS_{i - L}$ (trailing stop line must be trending upwards).
- For `PUT`: $TS_i < TS_{i - L}$ (trailing stop line must be trending downwards).
- Lookback: `flip_core_slope_bars = 1` or `2`. Eliminates false flips against local momentum.

### 2. Minimum Candle Body Filter (`flip_core_use_min_body_filter`)
- Body size on signal bar:
  $$|Close_i - Open_i| \ge \text{min\_body\_atr} \times ATR_i \quad (\text{default } 0.15 \times ATR)$$
- Rejects doji candles and low-conviction crossovers.

### 3. Anti-Shock / Anti-Spike Filter (`flip_core_use_shock_filter`)
- True Range limit:
  $$TR_i \le \text{shock\_mult} \times ATR_i \quad (\text{default } 2.0 \times ATR)$$
- Prevents entries on extreme news candles that frequently cause sharp mean-reversion pullbacks.

### 4. Anti-Chop Cluster Filter (`flip_core_use_anti_chop`)
- Scans the last `flip_core_chop_lookback = 5` bars.
- Rejects signals if a rapid crossover alternation (`CALL` $\to$ `PUT` $\to$ `CALL`) occurred recently.

### 5. Volatility Corridor (`flip_core_use_vol_corridor`)
- Relative volatility ratio:
  $$R_{vol} = \frac{ATR_i}{SMA(ATR, 20)}$$
- Permitted operating corridor: $0.7 \le R_{vol} \le 1.6$. Blocks trading in flat dead zones or chaotic spikes.

### 6. EMA Trend Filter (`flip_core_use_ema_trend`)
- Assesses $EMA(50)$ trend alignment on current timeframe.
- Modes: `"both"`, `"priceAbove"`, or `"slope"`.

### 7. Higher Timeframe HTF Trend (`flip_core_use_htf_trend`)
- Aligns signals with higher timeframe candles (5m or 15m, `flip_core_htf_tf = 300`).
- Prevents trading counter to higher-order trend direction.

### 8. Signal Cooldown (`flip_core_reentry_gap_bars`)
- Enforces a minimum bar spacing between subsequent signals.

### 9. Stochastic Neutral Zone (`use_stoch_zone`)
- Ensures $Stochastic(14)$ is within $[20, 80]$ to avoid overextended breakouts.

### 10. Re-Entry Pullback Continuation
- **Signal Modes (`flip_core_signal_mode`)**:
  - `"flipOnly"` — primary UT Bot crossover signals only;
  - `"flip+reentry"` — primary flips plus safe trend continuation re-entries;
  - `"reentryOnly"` — pullback entries only.
- **Re-Entry Conditions**:
  1. Active trend state following a valid Flip;
  2. Retracement distance to UT line between $0.1 \times ATR$ and $0.5 \times ATR$;
  3. Reversal candle confirmation back into trend direction;
  4. Stack count cap per trend wave (`flip_core_reentry_max_stack = 3`).

### 11. Real-Time Expected Value ($EV+$) Analytics
- **Break-Even Winrate**:
  $$BE\_WR = \frac{100\%}{1 + \text{Payout}}$$
  *(At 92% payout: $BE = 52.08\%$. At 85% payout: $BE = 54.05\%$)*.
- **Expected Value per Trade ($EV\%$)**:
  $$EV\% = \Big[WR \times \frac{\text{Payout}}{100} - (100 - WR) \times 1.0\Big]\%$$
- Shown live in the terminal HUD before taking positions.

---

## 3. Configuration Parameters

Configurable via interactive CLI menu (Category `[7]`) or in `config.json`:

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

## 4. Usage Commands

```bash
# Interactive manual advisor CLI:
python analyzer_manual.py

# Multi-pair automatic scanner:
python analyzer_manual.py --auto

# Single pair analysis:
python analyzer_manual.py EURUSD_otc

# Full automated bot:
python analyzer_bot.py
```
