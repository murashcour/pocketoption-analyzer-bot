# PocketOption Analyzer Bot & Manual Advisor

[Русский](README.md) | [English](README.en.md)

High-precision algorithmic trading and market analysis engine for the **PocketOption** platform (Demo and Live accounts). Supports both **fully autonomous auto-trading** and an **interactive manual terminal advisor** with live terminal signal cards, real-time Expected Value (**EV+**) calculation, drawdown protection, and an adaptive stake progression ladder.

---

## ⚡ Key Highlights

### 1. Three Quantitative Trading Strategies
- **⚡ Flip Core EV+** (Flagship Quantitative Strategy):
  - Driven by the **UT Bot (Wilder ATR)** dynamic trailing stop line.
  - **11 Smart Noise Reduction Filters**: Trailing stop slope filter, minimum candle body (doji rejection), anti-spike/shock filter, anti-chop cluster filter, relative volatility corridor, EMA trend filter, higher timeframe (HTF) trend confirmation, signal cooldown, and stochastic zones.
  - **Re-Entry Pullback**: Trend continuation re-entries on verified pullbacks to the trailing line within an established impulse.
  - **EV+ Quantitative Analytics**: Real-time Expected Value ($EV\%$) and Break-Even Winrate ($BE\_WR$) dynamically calculated based on current broker payout rates.
- **🎯 SR_CCI (Support/Resistance + Fractals + CCI)**:
  - Dynamic support and resistance zones from Pivot High/Low fractals.
  - CCI(20) overbought/oversold filtering combined with 5m EMA(50) macro trend alignment.
- **📊 Classic Multi-TF**:
  - Triple-timeframe validation (1m + 5m + 15m) using RSI14, SMA14, EMA20, EMA50, and candlestick confirmation.

### 2. Adaptive Geometric Stake Ladder x1.3 (up to 13 steps)
- Gentle multiplier progression **x1.3** (starting from $1.00):
  `$1.00` → `$1.30` → `$1.69` → `$2.20` → `$2.86` → `$3.71` → ...
- Avoids the catastrophic blowup risks of classical doubling (x2.0) while comfortably sustaining sequences up to 13 steps.
- Built-in USD and percentage drawdown caps per step (`drawdown_mode: "usd"`).

### 3. Interactive Manual Terminal Advisor (`analyzer_manual.py`)
- Clean terminal signal card HUD featuring direction, current price, broker payout, expiration, recommended stake, and session series PnL.
- Real-time $EV\%$ and 24h winrate metrics.
- Scanning modes:
  - Automatic multi-pair scanner across all OTC and Real pairs (`--auto`);
  - Single pair scanner (`EURUSD_otc`);
  - Live broker payout table (`--list`).

### 4. Fully Autonomous Trading Bot (`analyzer_bot.py`)
- Automated execution via PocketOption WebSocket API.
- Integrated economic calendar filter (Investing.com / ForexFactory).
- Operating hours scheduler (6–23 MSK) and automatic asset rotation.

### 5. Dynamic EV Filter & Intelligent Pair Pool (`pairs_manager.py`)
- **Mathematical Expected Value**: $EV = (WR/100) \times (payout/100) - (1 - WR/100)$. Pairs require $EV \ge 0.05$.
- **3-Tier Fallback Mechanism**: If fewer than 2 pairs meet $EV \ge 0.05$, the pool automatically expands up to 6 top EV assets with strict $WR \ge 50\%$ and $total \ge 5$.
- **Incremental Rolling 48h History Updater (`download_history.py`)**: Background candle fetching every 15 minutes maintaining fresh backtests without halting trading.
- **Web Monitoring Panel (`web_panel.py`)**: Web UI (port 8080) with real-time balance, series progression, drawdown protection counters, and streaming logs.

---

## 🛠️ Project Structure

```text
├── analyzer_bot.py           # Core automated trading bot
├── analyzer_manual.py        # Interactive CLI manual trading advisor
├── strategy_flip_core.py     # Flip Core EV+ engine (11 smart filters, Re-Entry, EV+)
├── strategy_sr_cci.py        # Support/Resistance + Fractals + CCI strategy
├── strategy_classic.py       # Classic Multi-TF strategy (1m/5m/15m)
├── strategy_orchestrator.py  # Central strategy dispatcher and router
├── config_manager.py         # 2-level interactive CLI configuration menu (7 categories)
├── execution_engine.py       # Trade execution engine and series progression
├── trader_state.py           # Account state machine, steps, and drawdown tracking
├── pairs_manager.py          # Currency pairs manager, asset rotation, and payouts
├── market_data.py            # Real-time candles and quote streaming
├── news_filter.py            # Macroeconomic calendar news filter
├── indicators.py             # Technical indicator library (ATR, RSI, EMA, SMA, CCI)
├── hud.py / hud_show.py      # Terminal HUD and live status visualization
├── flip_core_real.py         # Historical backtester simulating PocketOption expirations
├── smoke_test.py             # AST syntax and name resolution smoke test
├── config.default.json       # Master default configuration file
└── docs/                     # Full technical documentation (FLIP_CORE, CONFIG, SETUP, SSID)
```

---

## 🚀 Quick Start

### 1. Clone and Install

```bash
git clone https://github.com/murashcour/pocketoption-analyzer-bot.git
cd pocketoption-analyzer-bot

# Set up virtual environment
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Configure PocketOption SSID
Save your PocketOption session token to `~/.po_ssid`:
```bash
echo '42["auth",{"session":"...","isDemo":1,...}]' > ~/.po_ssid
chmod 600 ~/.po_ssid
```
*(See [docs/SSID.en.md](docs/SSID.en.md) for step-by-step instructions).*

### 3. Interactive Configuration Menu
Launch the interactive configuration interface:
```bash
python analyzer_manual.py
# or
python analyzer_bot.py
```
Menu sections:
1. `[1]` 🎯 Strategies (`FlipCore`, `SR_CCI`, `Classic`, `ALL`)
2. `[2]` 📈 Martingale & Stake Sizing (x1.3 Ladder, up to 13 steps)
3. `[3]` 🛡️ Risk Management (USD & % drawdown, cooldown pause)
4. `[4]` ⏱️ Expiration & Schedule (6–23 MSK working hours)
5. `[5]` 💱 Pairs & Payouts (Corridors, asset rotation)
6. `[6]` 📰 News Filter
7. `[7]` ⚡ Flip Core EV+ (11 Smart Filters, Re-Entry, EV)

---

## 🎮 Usage Modes

### 1. Manual Advisor
The advisor analyzes quotes in real time and prints a signal card:

```text
╔══════════════════════════════════════════════════════════╗
║ 🎯 POCKET OPTION — TRADING SIGNAL (M1)                   ║
╠══════════════════════════════════════════════════════════╣
║ Pair:            EURUSD_otc   (Payout: 92%)              ║
║ Current Price:   1.08500                                 ║
║ Direction:       ⬆ CALL (BUY / UP)                       ║
╠══════════════════════════════════════════════════════════╣
║ ENTRY PARAMETERS (ENTER MANUALLY):                       ║
║ 👉 Expiration:   1 min (60s)                             ║
║ 👉 Stake:        $1.00 (Step 1/13, x1.3)                 ║
╠══════════════════════════════════════════════════════════╣
║ STRATEGY SIGNALS:                                        ║
║   • FlipCore  : CALL ⬆ (EV: +11.4%, BE: 52.1%)          ║
║   • SR_CCI    : CALL ⬆                                   ║
╠══════════════════════════════════════════════════════════╣
║ ⚠️  Open the trade manually in the PocketOption terminal. ║
╚══════════════════════════════════════════════════════════╝
```

CLI commands:
```bash
# Auto-scan across all eligible pairs:
python analyzer_manual.py --auto

# Scan a single asset:
python analyzer_manual.py EURUSD_otc

# Display active broker payouts:
python analyzer_manual.py --list
```

### 2. Autonomous Trading Bot
To run in a background session on a server:
```bash
./run.sh
```
To gracefully stop:
```bash
./stop.sh
```

---

## 🧪 Testing & Verification

```bash
# AST validation and module smoke test:
python3 smoke_test.py

# Run Flip Core backtester:
python3 flip_core_real.py
```

---

## 📚 Documentation

- [docs/FLIP_CORE.en.md](docs/FLIP_CORE.en.md) — Comprehensive Flip Core EV+ mathematical specification.
- [docs/CONFIG.en.md](docs/CONFIG.en.md) — Full configuration parameter guide.
- [docs/SETUP.en.md](docs/SETUP.en.md) — Server setup guide.
- [docs/SSID.en.md](docs/SSID.en.md) — How to obtain session token.
- [docs/TROUBLESHOOTING.en.md](docs/TROUBLESHOOTING.en.md) — Troubleshooting common issues.

---

## ⚠️ Risk Disclaimer

This software is developed strictly for research, testing, and educational purposes. Binary options trading involves substantial financial risk. The author assumes no responsibility for financial losses incurred through the use of this software.
