# Full Configuration Specification (config.json)

[English](CONFIG.en.md) | [Русский](CONFIG.md)

All bot and manual advisor settings are stored in `config.json` (defaults are documented in `config.default.json`). Both `analyzer_bot.py` and `analyzer_manual.py` feature a clean 2-level interactive terminal menu categorized into 7 sections.

---

## 7 Configuration Categories

```text
╔══════════════════════════════════════════════════════════════════════════╗
║ 🤖 POCKET OPTION ANALYZER BOT — CONFIGURATION MENU                       ║
╠══════════════════════════════════════════════════════════════════════════╣
║  [1] 🎯 Trading Strategies (SR_CCI, Classic, FlipCore, ALL)              ║
║  [2] 📈 Martingale & Stake Sizing (x1.3 Ladder, Geometric, Steps)         ║
║  [3] 🛡️ Risk Management & Limits (Drawdown, Auto-stop, Pause)            ║
║  [4] ⏱️ Expiration & Trading Hours (MSK Working Hours)                   ║
║  [5] 💱 Currency Pairs & Payouts (Corridors, Rotation, WR Filter)         ║
║  [6] 📰 News Filter (Investing.com / ForexFactory Calendar)              ║
║  [7] ⚡ Flip Core EV+ (11 Smart Filters, Re-Entry, EV Analytics)         ║
╠══════════════════════════════════════════════════════════════════════════╣
║  [Enter] 🚀 START TRADING  |  [r] 🔄 Reset  |  [q] 🛑 Exit                ║
╚══════════════════════════════════════════════════════════════════════════╝
```

---

## [1] 🎯 Trading Strategies

| Parameter | Default | Description |
|---|---|---|
| `strategy_mode` | `"SR_CCI"` | Active strategy: `SR_CCI`, `Classic`, `FlipCore`, `ALL` (multi-strategy analysis) |
| `min_confirmations` | `3` | Min. indicator confirmations required for Classic (out of 4) |
| `sr_cci_left` | `4` | Pivot High/Low fractal left wing lookback for SR_CCI |
| `sr_cci_right` | `2` | Pivot High/Low fractal right wing lookback for SR_CCI |
| `cci_filter_enabled` | `false` | Enable/disable CCI(20) overbought/oversold boundaries |
| `sr_cci_trend_filter_enabled` | `true` | Higher-order trend confirmation via 5m EMA(50) for SR_CCI |

---

## [2] 📈 Martingale & Stake Sizing

Features a gentle geometric progression (x1.3 multiplier starting at $1.00) sustaining up to 13 steps without exponential balance blowups:

| Parameter | Default | Description |
|---|---|---|
| `adaptive_martingale` | `true` | Adaptive progression ladder (x1.3 multiplier, starting at $1.0) |
| `adaptive_multiplier` | `1.3` | Multiplier applied on each step |
| `adaptive_max_steps` | `13` | Maximum number of ladder steps |
| `geometric_start_bet` | `1.0` | Initial trade amount ($) |
| `fixed_steps` | `[1.0, 2.3, 5.29, 12.17, 27.98, 64.36]` | Fixed stake array if adaptive mode is disabled |
| `martingale_enabled` | `false` | Classical doubling x2.0 (not recommended) |

---

## [3] 🛡️ Risk Management & Limits

| Parameter | Default | Description |
|---|---|---|
| `drawdown_mode` | `"usd"` | Drawdown control mode: `"usd"` (per-step USD cap) or `"percent"` (%) |
| `max_drawdown_usd_per_steps` | `{...}` | USD drawdown thresholds per ladder step |
| `max_drawdown_percent` | `25` | Maximum account drawdown threshold (%) |
| `pause_after_losses` | `10` | Consecutive loss limit before activating cooldown pause |
| `pause_after_losses_sec` | `1800` | Cooldown pause duration (30 minutes) |
| `max_trades_enabled` | `true` | Session trade count cap |
| `max_trades_count` | `1000` | Total trades limit before automatic shutdown |

---

## [4] ⏱️ Expiration & Trading Hours

| Parameter | Default | Description |
|---|---|---|
| `expiration` | `60` | Default trade expiration in seconds (60s = 1m) |
| `work_hours_enabled` | `true` | Restrict trading to specified schedule |
| `work_hours` | `[6, ..., 23]` | Active hours in Moscow time (MSK) |
| `timezone` | `"Europe/Moscow"` | Reference timezone |
| `candle_start_max_sec` | `8` | Maximum acceptable entry window at new bar opening (sec) |

---

## [5] 💱 Currency Pairs & Payouts

| Parameter | Default | Description |
|---|---|---|
| `payout_min_otc` | `80` | Minimum payout threshold for OTC pairs (%) |
| `payout_max_otc` | `92` | Maximum payout threshold for OTC pairs (%) |
| `payout_min_real` | `80` | Minimum payout threshold for Real Forex pairs (%) |
| `payout_max_real` | `92` | Maximum payout threshold for Real Forex pairs (%) |
| `include_real` | `true` | Trade real Forex assets (Mon–Fri) |
| `payout_recheck_sec` | `600` | Broker payout rates update interval (10 min) |
| `skip_before_change_plus` | `1` | Empty scans after win before switching pair |
| `skip_before_change_minus` | `1` | Empty scans after loss before switching pair |
| `pair_stats_enabled` | `true` | Enable 48h backtest pair filtering |
| `pair_stats_min_winrate` | `50.0` | Minimum historical winrate (%) |
| `min_ev` | `0.05` | Expected Value threshold: $EV = (WR/100) \times (payout/100) - (1 - WR/100) \ge 0.05$ |
| `min_total_trades` | `5` | Minimum backtest sample trades required |
| `min_pool_size` | `2` | Minimum approved pairs before fallback triggers |
| `target_pool_size` | `6` | Target size of active scanning pool |
| `min_ev_live` | `-0.10` | Live on-the-fly EV guard against collapsed broker payouts |
| `history_update_interval_sec` | `900` | Background history incremental fetch interval (15 min) |
| `history_window_hours` | `48.0` | Historical analysis rolling window (48 hours) |
| `history_update_count` | `50` | Number of candles to fetch incrementally per pair |

---

## [6] 📰 News Filter

| Parameter | Default | Description |
|---|---|---|
| `news_enabled` | `true` | Enable macroeconomic event filter |
| `news_importance_min` | `2` | Minimum news impact (2 = Medium / 2 bulls, 3 = High / 3 bulls) |
| `news_pre_pause_min` | `10` | Pre-event pause in minutes |
| `news_post_pause_min` | `20` | Post-event pause in minutes |
| `news_currencies` | `["USD", "EUR", "GBP", "JPY"]` | Currencies monitored |

---

## [7] ⚡ Flip Core EV+ (Smart Filters & Re-Entry)

| Parameter | Default | Description |
|---|---|---|
| `flip_core_atr_period` | `14` | Wilder ATR calculation period |
| `flip_core_atr_mult` | `1.0` | Trailing stop ATR multiplier |
| `flip_core_signal_mode` | `"flipOnly"` | Signal dispatch mode: `"flipOnly"`, `"flip+reentry"`, `"reentryOnly"` |
| `flip_core_use_slope_filter` | `true` | Trailing stop line slope filter |
| `flip_core_slope_bars` | `1` | Bar lookback for slope calculation |
| `flip_core_use_min_body_filter`| `true` | Minimum candle body filter (rejects dojis) |
| `flip_core_min_body_atr` | `0.15` | Minimum body size as fraction of ATR |
| `flip_core_use_shock_filter` | `true` | Anti-spike / anti-shock filter (TR <= shock_mult * ATR) |
| `flip_core_shock_mult` | `2.0` | Spike multiplier threshold (2.0x ATR) |
| `flip_core_use_anti_chop` | `true` | Anti-chop cluster filter in flat conditions |
| `flip_core_chop_lookback` | `5` | Lookback bar window for whip-saw detection |
| `flip_core_use_vol_corridor` | `false` | Relative volatility corridor (ATR / SMA(20)) |
| `flip_core_vol_low` | `0.7` | Lower relative volatility boundary |
| `flip_core_vol_high` | `1.6` | Upper relative volatility boundary |
| `flip_core_use_ema_trend` | `false` | Baseline EMA(50) trend filter |
| `flip_core_ema_len` | `50` | EMA trend period |
| `flip_core_ema_mode` | `"both"` | Mode: `"both"`, `"priceAbove"`, or `"slope"` |
| `flip_core_use_htf_trend` | `false` | Higher timeframe trend filter |
| `flip_core_htf_tf` | `300` | HTF interval in seconds (300s = 5m) |
| `flip_core_reentry_gap_bars` | `2` | Minimum cooldown bars between subsequent signals |
| `flip_core_reentry_max_stack` | `3` | Maximum Re-Entry entries per trend run |
| `flip_core_reentry_min_dist_atr`| `0.1` | Minimum retracement distance to line (ATR ratio) |
| `flip_core_reentry_max_dist_atr`| `0.5` | Maximum retracement distance to line (ATR ratio) |

For full mathematical documentation of Flip Core EV+, see [docs/FLIP_CORE.en.md](FLIP_CORE.en.md).
