"""Two small views: does everything answer (--quick), and how far is the run (--status)."""

import time
from datetime import datetime, timezone, timedelta

import requests
import yfinance as yf

import config
from backtest import collect, settings
from llm.validate import check_ollama
from scrapers.gdelt_scraper import fetch_headlines

SAMPLE_HEADLINES = [
    {"headline": title, "source": "sample", "published_at": "2026-01-01T00:00:00Z"}
    for title in ("Gold steadies as traders await Fed decision", "Central banks add to gold reserves",
                  "Dollar slips after weak jobs data", "Gold ETF inflows rise for third week",
                  "Miners report flat quarterly output")
]


def _yahoo():
    history = yf.Ticker("GLD").history(period="5d", interval="1h")
    if history.empty:
        raise ValueError("no prices returned")
    return f"GLD last traded at ${history['Close'].iloc[-1]:.2f}"


def _gdelt():
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=config.MAX_HEADLINE_AGE_HOURS)
    for wait in (10, 20, None):
        try:
            articles = fetch_headlines(collect.QUERIES["Gold"], start, end, settings.GDELT_MAX_RECORDS)
            return collect.clean_headlines(articles, start, end)
        except (requests.exceptions.RequestException, ValueError) as e:
            if wait is None:
                raise
            print(f"  GDELT is busy or slow, trying again in {wait}s ({str(e)[:60]}...)", flush=True)
            time.sleep(wait)


def quick_check():
    """One real request to each service. Saves nothing. Returns True if all of them work."""
    results = {}

    results["Ollama"] = check_ollama()

    print("Checking Yahoo prices...", flush=True)
    try:
        print(f"  OK: {_yahoo()}")
        results["Yahoo"] = True
    except Exception as e:
        print(f"  FAIL: {e}")
        results["Yahoo"] = False

    print("Checking GDELT headlines...", flush=True)
    headlines = []
    try:
        headlines = _gdelt()
        results["GDELT"] = len(headlines) >= collect.MIN_HEADLINES
        print(f"  {'OK' if results['GDELT'] else 'FAIL'}: {len(headlines)} gold headlines")
        for h in headlines[:3]:
            print(f"    - {h['headline'][:90]}")
    except Exception as e:
        print(f"  FAIL: {str(e)[:150]}")
        results["GDELT"] = False

    if results["Ollama"]:
        real = len(headlines) >= collect.MIN_HEADLINES
        print(f"Asking Gemma to score {'those' if real else 'five made-up sample'} headlines...",
              flush=True)
        started = time.monotonic()
        answer = collect._score("Gold", headlines if real else SAMPLE_HEADLINES)
        results["Gemma"] = answer is not None and answer["reasoning"] != "Parse error"
        if results["Gemma"]:
            print(f"  OK in {time.monotonic() - started:.0f}s: gold is {answer['sentiment']} "
                  f"(confidence {answer['confidence']:.2f})\n    Why: {answer['reasoning']}")
        else:
            print("  FAIL: no usable answer")

    failed = [name for name, ok in results.items() if not ok]
    print(f"\n{'NOT READY: ' + ', '.join(failed) if failed else 'ALL GOOD'}")
    return not failed


def show_status():
    """Progress of a run, from its saved data. Safe to use while it is running."""
    if not collect.DB_PATH.exists():
        print("No run has been started yet.")
        return
    conn = collect.connect()
    opens, _ = collect.load_prices(conn)
    found = collect.coverage(conn, collect.trading_days(opens))
    done = found["planned"] - found["not_collected"]
    share = done / found["planned"] if found["planned"] else 0
    print(f"[{'#' * int(share * 30):.<30}] {share:.1%}  ({done:,} of {found['planned']:,})")
    print(f"{found['scored']:,} scored, {found['too_few_headlines']:,} with too few headlines")
    scores = collect.load_scores(conn)
    if len(scores):
        print("\nLatest scores:")
        for row in scores.tail(6).itertuples():  # in the order they were saved
            print(f"  {row.day}  {row.commodity:<14} {row.sentiment:<8} {row.confidence:.2f}  "
                  f"{row.reasoning[:90]}")
