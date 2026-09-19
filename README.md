# CommodiScan

CommodiScan is a local commodities trading signal system. It runs entirely on your own machine — no data or news gets sent to an external LLM. **Phase 1** (this codebase) is the data ingestion layer: it collects commodity prices and related news headlines and stores them in a local SQLite database. Later phases will use that data to generate trading signals with a locally-run LLM.

## What it tracks

| Commodity | Ticker |
|---|---|
| WTI Crude Oil | `CL=F` |
| Brent Crude Oil | `BZ=F` |
| Natural Gas | `NG=F` |
| Gold | `GC=F` |
| Copper | `HG=F` |

Prices come from Yahoo Finance (via `yfinance`). News headlines come from [NewsAPI](https://newsapi.org/), one search per commodity.

## Prerequisites

- Python 3.11 or newer (any modern Python 3 should work)
- A free NewsAPI account (see below)
- macOS/Linux/Windows terminal access

## 1. Get a free NewsAPI key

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
python scrapers/news_scraper.py
```

You should see a summary of how many new headlines were added per commodity. Running it again immediately should add 0 new headlines, since duplicates (by URL) are skipped.

## 5. Run it continuously

The scheduler automates both jobs so you don't have to run them by hand:

```bash
python scheduler/main.py
```

When it starts, it immediately runs both the news scraper and price fetcher once. After that, it keeps running in the background of your terminal, following this schedule (all times US Eastern, Monday–Friday only):

- **Prices** — every 15 minutes, between 09:15 and 16:30 ET
- **News** — every 30 minutes, between 09:15 and 16:30 ET

This matches the hours markets are actively trading, so no data collection happens overnight or on weekends. Leave the terminal window open while it runs — you'll see a log line every time a job starts and whether it succeeded or failed. Press `Ctrl+C` to stop it.

## Project structure

```
commodiscan/
├── data/
│   └── database.py       # SQLite schema + insert/query helpers
├── scrapers/
│   ├── news_scraper.py   # Pulls headlines from NewsAPI
│   └── price_fetcher.py  # Pulls prices from yfinance
├── scheduler/
│   └── main.py           # Runs both scrapers on a schedule
├── tests/
├── requirements.txt
├── .env.example
└── .env                  # Your local secrets (not committed)
```

## Troubleshooting

- **`NEWSAPI_KEY not found`** — you haven't created `.env` yet, or it's missing the key. Repeat step 3.
- **No prices returned for a ticker** — Yahoo Finance can occasionally be slow or briefly unavailable; the price fetcher logs this and simply skips that ticker rather than crashing.
- **Nothing happens when the scheduler is running** — that's expected outside of 09:15–16:30 ET on weekdays. Check the log line — it'll say "outside trading window, skipping" if a scheduled tick fires early/late in that hour.
