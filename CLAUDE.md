# CommodiScan

A local LLM-powered commodities trading signal system. The LLM runs locally (no external LLM API calls) and generates trading signals from ingested market data and news.

## Status

**Phase 1: Data Ingestion Layer** — complete. SQLite database, price fetcher, news scraper, APScheduler-driven scheduler, and tests are all in place and verified.

**Phase 2: Local LLM Sentiment Analysis** — complete. Local Ollama-backed layer reads headlines from the database and produces structured sentiment output, validated end-to-end. See "Phase 2: LLM Integration" below.

**Phase 3: Signal, Sizing & Broker Integration** — complete in simulation; IBKR paper mode is tested against a fake TWS but not yet a real one. Turns sentiment output into sized paper trades via IBKR. See "Phase 3: Signals & Broker" below.

## Tracked Commodities

| Commodity | yfinance Ticker |
|---|---|
| WTI Crude Oil | `CL=F` |
| Natural Gas | `NG=F` |
| Gold | `GC=F` |
| Copper | `HG=F` |

## Tech Stack

- **Python 3.14** (target was 3.11, but that version isn't installed on the dev machine; venv was created with the system Python 3.14.6 instead — revisit if 3.11-specific behavior becomes a blocker)
- **SQLite** — persistence for prices, news, and signals
- **APScheduler** — scheduled/recurring ingestion jobs
- **GDELT** (primary) + **NewsAPI** (optional, 24h delay on the free plan) — news ingestion
- **yfinance** — commodity price data
- **Ollama** running **Gemma 4 E4B** at `localhost:11434` — local LLM sentiment analysis (Phase 2, no external LLM API calls)
- **ib_insync** — Python client for Interactive Brokers TWS API (Phase 3, paper trading)

## Environment Setup

Always use a virtual environment — never install packages globally.

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

When adding a new dependency, install it inside the activated venv and update `requirements.txt` (prefer `pip freeze > requirements.txt` or a manually pinned entry).

Always activate the virtual environment before running any Python commands.
The venv is located at ./venv and is activated with: source venv/bin/activate
When running shell commands, always prefix with: source venv/bin/activate &&

## Phase 2: LLM Integration

New scripts for this phase live in `/llm`.

The LLM reads headlines already stored in the `headlines` table (written by Phase 1's news scraper) and returns structured sentiment analysis. It calls a local Ollama instance (Gemma 4 E4B) at `localhost:11434` — never an external/hosted LLM API.

**Sentiment output schema** (JSON):

```json
{
  "sentiment": "bullish | bearish | neutral",
  "confidence": 0.0,
  "reasoning": "one sentence string",
  "key_factors": ["up to 3 strings"]
}
```

- `sentiment` — one of exactly `bullish`, `bearish`, `neutral`
- `confidence` — float between 0.0 and 1.0
- `reasoning` — a single sentence
- `key_factors` — list of up to 3 short strings

Every call to Ollama must handle the case where it's unavailable (not running, connection refused, timeout) — log and skip rather than crashing, matching the failure-handling pattern already used in `scrapers/price_fetcher.py` and `scrapers/news_scraper.py`.

## Phase 3: Signals & Broker

New scripts for this phase live in `/signals` (signal generation and position sizing) and `/broker` (IBKR integration).

**Trading instruments** — commodity ETFs are traded as proxies for the futures tickers used elsewhere in this project:

| Commodity | Futures Ticker | ETF Proxy |
|---|---|---|
| WTI Crude Oil | `CL=F` | `USO` |
| Natural Gas | `NG=F` | `UNG` |
| Gold | `GC=F` | `GLD` |
| Copper | `HG=F` | `COPX` |

**Broker**: IBKR TWS, running locally on port `7497` (paper trading), via `ib_insync`.

**Long-only**: bearish sentiment means no entry. Nothing may open a short.

**Modes** (`config.py`, from `.env`): `BROKER_MODE=simulation|paper`, each with its own database file. `AUTO_APPROVE` applies to the scheduler, which must never call `input()`.

**Threading**: scheduler jobs share one worker thread, so they never overlap. ib_insync needs an event loop in that thread; `IBKRBridge.connect()` creates it.

**Trade history**: every exit goes through `portfolio.close_position()`, which writes to the `trades` table at the actual fill price.

**Position sizing**: half-Kelly, weighted by the LLM's `confidence` score.

**Risk parameters**:
- Starting capital: $10,000
- Max allocation per commodity: 15% of portfolio
- Max total deployment: 60% of portfolio
- Minimum confidence to act on a signal: 0.60
- Cooldown between trades on the same commodity: 24 hours
- Maximum sentiment age: 24 hours; maximum headline age: 72 hours
- Stop-loss: 5%
- Take-profit: 8%

## Historical test

`python -m backtest` (package `/backtest`) tests the live prompt, model and thresholds on past headlines. `replay.py` runs the live modules themselves with the clock, prices and database swapped, so live code must take the time from `clock.now()`. `settings.py` holds the rules: do not tune them, the prompt or the thresholds to improve the results. Data is cached in `data/backtest.db`; results go to `backtest/results/` and the README block between the `backtest` markers.

## Secrets

The NewsAPI key must be loaded from an environment variable (e.g. via a `.env` file, gitignored) — never hardcode API keys in source.

## Conventions

- Keep ingestion sources (price data vs. news) in separate modules; they have different failure modes and rate limits and should not share error handling.
- SQLite writes from scheduled jobs should be idempotent (safe to re-run without duplicating rows) since APScheduler jobs can overlap or retry.
- Ticker symbols and commodity metadata should live in one place, not be re-declared per module.
- LLM calls to Ollama must not crash the caller when Ollama is unavailable — same graceful-degradation approach used for external data sources in Phase 1.
- Risk parameters (position limits, cooldown, stop-loss/take-profit, confidence threshold) should live in one place, not be re-declared per module — same rationale as ticker/commodity metadata.
- IBKR calls must not crash the caller when TWS is unavailable — same graceful-degradation approach used for Ollama and Phase 1 data sources.
