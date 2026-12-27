# CommodiScan

CommodiScan is a local commodities paper-trading system. It collects prices and news headlines, scores the headlines with an LLM running on your own machine (Gemma via Ollama), and turns bullish scores into sized, risk-limited trades in commodity ETFs. Trades are either simulated or sent to an Interactive Brokers **paper** account. It never trades real money.

How a trade happens:

1. Headlines (GDELT, plus NewsAPI if you have a key) and prices are stored in SQLite.
2. The LLM rates each commodity bullish, bearish or neutral, with a confidence score.
3. Bullish scores above 0.60 become buy signals, sized by half-Kelly and capped at 15% per commodity and 60% in total. The system is **long-only**: bearish means staying out.
4. Positions close automatically at a 5% loss or an 8% gain, and every closed trade is recorded.

## What it tracks

| Commodity | Ticker |
|---|---|
| WTI Crude Oil | `CL=F` |
| Natural Gas | `NG=F` |
| Gold | `GC=F` |
| Copper | `HG=F` |

Prices come from Yahoo Finance (via `yfinance`). News headlines come from [GDELT](https://www.gdeltproject.org/) (free, no key) and, optionally, [NewsAPI](https://newsapi.org/), whose free plan delays articles by 24 hours. Trades use the ETFs USO, UNG, GLD and COPX.

## Prerequisites

- Python 3.11 or newer (any modern Python 3 should work)
- [Ollama](https://ollama.com/) with the model installed: `ollama pull gemma4:e4b`
- Optional: a free NewsAPI account (see below)
- Optional, for paper trading at a broker: IBKR Trader Workstation, logged in to a paper account
- macOS/Linux/Windows terminal access

## 1. Get a free NewsAPI key (optional)

1. Go to [newsapi.org/register](https://newsapi.org/register) and sign up — it's free, no credit card required.
2. Once logged in, your API key is shown on your account page.
3. Copy it — you'll paste it into `.env` in step 4 below.

The free "Developer" plan is meant for local development and testing (not production use), and has a daily request limit. That's fine for this project, since we're only doing a handful of searches per run.

## 2. Set up the project

Clone or download this repository, then from the project root:

```bash
# Create a virtual environment
python3 -m venv venv

# Activate it
source venv/bin/activate        # macOS/Linux
venv\Scripts\activate           # Windows

# Install dependencies
pip install -r requirements.txt
```

Always work inside the activated virtual environment (`venv`) so dependencies stay isolated from the rest of your system.

## 3. Configure your API key

Copy the example env file and fill in your real key:

```bash
cp .env.example .env
```

Then open `.env` in a text editor and replace the placeholder with the key you copied from NewsAPI:

```
NEWSAPI_KEY=your_actual_key_here
```

`.env` is gitignored, so your key never gets committed.

## 4. Try it out

With the virtual environment still active, you can run each piece individually to confirm everything works.

**Set up the database** (creates `data/commodiscan.db` with the required tables):

```bash
python data/database.py
```

**Fetch current prices:**

```bash
python scrapers/price_fetcher.py
```

You should see each commodity's price printed, followed by a summary like `4 prices stored, 0 failed`.

**Fetch news headlines:**

```bash
python scrapers/gdelt_scraper.py
python scrapers/news_scraper.py    # only with a NewsAPI key
```

You should see a summary of how many new headlines were added per commodity. Running it again immediately should add 0 new headlines, since duplicates (by URL) are skipped.

## 5. Run it continuously

The scheduler automates everything so you don't have to run them by hand:

```bash
python scheduler/main.py
```

When it starts, it immediately runs the news scrapers and price fetcher once. After that, it keeps running in the background of your terminal, following this schedule (all times US Eastern, Monday–Friday only):

- **Prices** — every 15 minutes, between 09:15 and 16:30 ET
- **News**, then **sentiment** — every 30 minutes, between 09:15 and 16:30 ET
- **Signals and trades** — every 30 minutes, 09:30 to 16:00 ET
- **Stop-loss / take-profit** — every 10 minutes, 09:30 to 16:00 ET

Exchange holidays are not checked. No data collection happens overnight or on weekends. Leave the terminal window open while it runs — you'll see a log line every time a job starts and whether it succeeded or failed. Press `Ctrl+C` to stop it.

The scheduler never asks for approval. Set `AUTO_APPROVE=false` in `.env` to record signals without trading them. To run the pipeline once and approve each trade by hand, use `python run_pipeline.py`.

## 6. See the results

```bash
python signals/performance.py
```

This lists every closed trade, the win rate and the P&L. Simulated fills include a cost of 0.05% per side.

## 7. Paper trading through IBKR (optional)

Not needed for simulated trading, which tracks everything in the app. This path has only been tested against a fake TWS server.

1. Start TWS, log in to your **paper** account, and enable the API on port 7497 (Global Configuration > API > Settings, with "Read-Only API" off).
2. Set `BROKER_MODE=paper` in `.env` and restart the scheduler.

Paper trading uses its own database (`data/commodiscan_paper.db`), separate from simulation. The system refuses to trade if the account is not a paper account, or if TWS holds a different number of shares than it expects. Orders that do not fill within 30 seconds are cancelled. Prices are 15 minutes delayed unless you have a market data subscription, so stops trigger late.

## 8. Historical test

Do the LLM's scores predict the next day's price move, and would trading on them have beaten simple alternatives? It uses real past headlines, real prices and the real model. The rules are fixed in `backtest/settings.py`.

- **Data:** each US trading day since February 2025, after Gemma 4's January 2025 knowledge cutoff, so the model cannot already know what happened.
- **No hindsight:** each score uses only headlines GDELT had seen by 09:00 ET. The trade is made at that day's open or later.
- **Main test:** the correlation between each score and the return from that day's open to the next, compared with the same scores shifted to the wrong dates.
- **Trading test:** the live trading code itself is replayed hour by hour from a $10,000 start, with the same sizing, limits, stop-loss, take-profit and cooldown, then compared with buy-and-hold and 20-day momentum, after costs.

```bash
python -m backtest
```

`python -m backtest --quick` first checks that every service answers, and `python -m backtest --status` in a second terminal shows the progress. The run needs Ollama and can take most of a day, because GDELT refuses many requests at random. It saves as it goes, so stop it with `Ctrl+C` and run the same command to resume. `python -m backtest --report-only` rebuilds the report from what is already saved. `python signals/performance.py --replay` lists the trades.

<!-- backtest:start -->
> **Partial run:** 1 of 1,904 planned commodity-days are not collected yet, so these numbers can change.

**Result:** There is no reliable evidence that the scores predict next-day moves.

1,741 scores over 457 trading days, 2025-02-03 to 2026-12-23. Bullish and bearish calls were right 52.4% of the time (95% interval 49.7% to 55.0%); always saying "up" would have been right 53.5% of the time. Correlation with the next-day return: +0.036 (p = 0.060).

Starting from $10,000, the replay ended with $12,141 after 178 closed trades (96 by stop-loss, 82 by take-profit): 46.1% were profitable, and the average trade made +0.87%. 3 positions were still open at the end.

| | Return | Sharpe | Worst drop | Average invested |
|---|---|---|---|---|
| CommodiScan | +21.4% | 1.01 | -10.1% | 43% |
| Buy and hold | +22.3% | 0.84 | -11.6% | 60% |
| Momentum | +14.1% | 0.72 | -7.4% | 32% |

![Cumulative return after costs](backtest/results/returns.png)

[Full report](backtest/results/report.md)
<!-- backtest:end -->

## Tests

```bash
python -m pytest tests
```

Broker tests run against a small fake TWS server, so they need no IBKR account.

## Project structure

```
commodiscan/
├── clock.py           # The current time (rewound by the historical replay)
├── config.py          # Settings from .env, freshness limits
├── run_pipeline.py    # One full run, approving trades by hand
├── data/              # SQLite schema and queries
├── scrapers/          # Prices (yfinance) and news (GDELT, NewsAPI)
├── llm/               # Prompt, Ollama client, response parser
├── signals/           # Signals, sizing, approval, exits, performance
├── broker/            # IBKR paper trading and simulated fills
├── scheduler/         # Unattended operation
├── backtest/          # Historical test of the signal
└── tests/
```

## Troubleshooting

- **`NEWSAPI_KEY not found`** — harmless if you only use GDELT. Otherwise repeat step 3.
- **No prices returned for a ticker** — Yahoo Finance can occasionally be slow or briefly unavailable; the price fetcher logs this and simply skips that ticker rather than crashing.
- **Nothing happens when the scheduler is running** — that's expected outside of 09:15–16:30 ET on weekdays. Check the log line — it'll say "outside trading window, skipping" if a scheduled tick fires early/late in that hour.
