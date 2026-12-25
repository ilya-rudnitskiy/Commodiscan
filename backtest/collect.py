"""Collects past prices and headlines and scores them. Everything is cached, so it resumes."""

import hashlib
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

import config
from backtest import settings
from llm.analyser import HEADLINE_LIMIT, MIN_HEADLINES
from llm.ollama_client import MODEL, query_ollama
from llm.prompt_builder import SYSTEM_PROMPT, build_commodity_prompt
from llm.response_parser import parse_llm_response
from scrapers.gdelt_scraper import (
    SEARCH_TERMS,
    SECONDS_BETWEEN_REQUESTS,
    fetch_headlines,
    parse_seendate,
)
from signals.signal_generator import ETF_PROXIES

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "backtest.db"
EASTERN = ZoneInfo("America/New_York")
QUERIES = dict(SEARCH_TERMS.values())  # commodity -> GDELT query
RETRY_WAITS_SECONDS = (15, 60)
MAX_CONSECUTIVE_FAILURES = 5


class CollectionStopped(Exception):
    pass


def _hash(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:12]


def headline_version(commodity):
    return _hash(
        QUERIES[commodity],
        config.MAX_HEADLINE_AGE_HOURS,
        settings.GDELT_MAX_RECORDS,
        settings.DECISION_TIME_ET.isoformat(),
    )


def score_version(commodity):
    """Changes with the model, prompt or query, so old scores are never mixed with new ones."""
    return _hash(headline_version(commodity), MODEL, SYSTEM_PROMPT, HEADLINE_LIMIT, MIN_HEADLINES)


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS prices (
            ticker TEXT, day TEXT, open REAL, close REAL, PRIMARY KEY (ticker, day));
        CREATE TABLE IF NOT EXISTS headlines (
            commodity TEXT, day TEXT, version TEXT, headlines TEXT,
            PRIMARY KEY (commodity, day, version));
        CREATE TABLE IF NOT EXISTS scores (
            commodity TEXT, day TEXT, version TEXT, sentiment TEXT, confidence REAL,
            reasoning TEXT, headline_count INTEGER, PRIMARY KEY (commodity, day, version));
        """
    )
    return conn


# --- prices ---

def update_prices(conn):
    # Extra history so that momentum exists on the first test day.
    start = settings.START_DATE - timedelta(days=60)
    today = datetime.now(EASTERN).date()
    for ticker in ETF_PROXIES.values():
        try:
            history = yf.Ticker(ticker).history(
                start=start.isoformat(), end=today.isoformat(), auto_adjust=True
            )
        except Exception as e:
            print(f"Could not download {ticker} prices: {e}")
            continue
        history = history.dropna(subset=["Open", "Close"]) if len(history) else history
        if history.empty:
            print(f"No prices returned for {ticker}; using saved ones if there are any.")
            continue
        rows = [
            (ticker, index.date().isoformat(), float(row.Open), float(row.Close))
            for index, row in history.iterrows()
        ]
        with conn:  # replace the whole series: past prices are re-adjusted for dividends
            conn.execute("DELETE FROM prices WHERE ticker = ?", (ticker,))
            conn.executemany("INSERT INTO prices VALUES (?, ?, ?, ?)", rows)


def load_prices(conn):
    """Open and close prices, with one row per day and one column per commodity."""
    frame = pd.read_sql("SELECT * FROM prices", conn)
    commodities = {ticker: commodity for commodity, ticker in ETF_PROXIES.items()}
    missing = set(commodities) - set(frame["ticker"])
    if missing:
        raise SystemExit(f"No prices for {sorted(missing)}. Check your connection and rerun.")
    opens, closes = (
        frame.pivot(index="day", columns="ticker", values=field)
        .rename(columns=commodities)[list(ETF_PROXIES)]
        .dropna()
        for field in ("open", "close")
    )
    return opens, closes


def trading_days(opens):
    """Trading days in the test. The last priced day is left out: it has no next open yet."""
    return [d for d in opens.index[:-1] if d >= settings.START_DATE.isoformat()]


# --- headlines and scores ---

def headline_window(day):
    end = datetime.combine(
        datetime.fromisoformat(day).date(), settings.DECISION_TIME_ET, tzinfo=EASTERN
    ).astimezone(timezone.utc)
    return end - timedelta(hours=config.MAX_HEADLINE_AGE_HOURS), end


def clean_headlines(articles, start, end):
    """Newest first, without repeats, and strictly inside the window.

    The window is checked here as well as in the request, because a headline from after
    the decision time would leak the future into the test.
    """
    kept, seen = [], set()
    for article in articles:
        title = (article.get("title") or "").strip()
        try:
            published = parse_seendate(article.get("seendate") or "")
        except ValueError:
            continue
        when = datetime.fromisoformat(published.replace("Z", "+00:00"))
        if not title or title in seen or not start <= when <= end:
            continue
        seen.add(title)
        kept.append(
            {"headline": title, "source": article.get("domain"), "published_at": published}
        )
    kept.sort(key=lambda h: h["published_at"], reverse=True)
    return kept[:HEADLINE_LIMIT]


class HeadlineSource:
    def __init__(self):
        self._last_request = 0.0

    def get(self, commodity, day):
        start, end = headline_window(day)
        for wait in (*RETRY_WAITS_SECONDS, None):
            pause = SECONDS_BETWEEN_REQUESTS - (time.monotonic() - self._last_request)
            time.sleep(max(0.0, pause))
            try:
                articles = fetch_headlines(
                    QUERIES[commodity], start, end, settings.GDELT_MAX_RECORDS
                )
                return clean_headlines(articles, start, end)
            except (requests.exceptions.RequestException, ValueError) as e:
                error = e
            finally:
                self._last_request = time.monotonic()
            if wait is not None:
                time.sleep(wait)
        print(f"  {commodity} {day}: no answer from GDELT ({error})")
        return None


def _headlines_for(conn, source, commodity, day):
    key = (commodity, day, headline_version(commodity))
    row = conn.execute(
        "SELECT headlines FROM headlines WHERE commodity = ? AND day = ? AND version = ?", key
    ).fetchone()
    if row:
        return json.loads(row[0])
    headlines = source.get(commodity, day)
    if headlines is not None:
        with conn:
            conn.execute("INSERT INTO headlines VALUES (?, ?, ?, ?)", (*key, json.dumps(headlines)))
    return headlines


def _score(commodity, headlines):
    system_prompt, user_prompt = build_commodity_prompt(commodity, headlines)
    for _ in range(2):  # the first call can time out while Ollama loads the model
        raw = query_ollama(user_prompt, system_prompt)
        if raw is not None:
            return parse_llm_response(raw, commodity)
    return None


def collect(conn, days):
    """Score every commodity on every day, newest first. Raises CollectionStopped if a
    service keeps failing; whatever was collected until then is kept."""
    source = HeadlineSource()
    failures = 0
    started = time.monotonic()
    done_now = 0

    for number, day in enumerate(sorted(days, reverse=True), start=1):
        worked = False
        for commodity in QUERIES:
            key = (commodity, day, score_version(commodity))
            if conn.execute(
                "SELECT 1 FROM scores WHERE commodity = ? AND day = ? AND version = ?", key
            ).fetchone():
                continue

            headlines = _headlines_for(conn, source, commodity, day)
            if headlines is not None and len(headlines) < MIN_HEADLINES:
                failures = 0
                continue  # the live system would not score this day either
            result = _score(commodity, headlines) if headlines is not None else None
            if result is None:
                failures += 1
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    raise CollectionStopped(
                        f"{failures} failures in a row, last at {commodity} {day}"
                    )
                continue

            failures = 0
            worked = True
            with conn:
                conn.execute(
                    "INSERT INTO scores VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (*key, result["sentiment"], result["confidence"], result["reasoning"],
                     len(headlines)),
                )
        if worked:
            done_now += 1
            left = (time.monotonic() - started) / done_now * (len(days) - number) / 3600
            print(f"  {day} done ({number}/{len(days)} days, about {left:.1f}h left)", flush=True)


def load_scores(conn):
    frame = pd.read_sql("SELECT * FROM scores", conn)
    current = frame["commodity"].map(score_version) == frame["version"]
    return frame[current].drop(columns="version")


def coverage(conn, days):
    """How many commodity-days were scored, had too little news, or were not collected."""
    wanted = set(days)
    scores = load_scores(conn)
    scored = {(c, d) for c, d in zip(scores["commodity"], scores["day"]) if d in wanted}
    too_few = set()
    for commodity, day, version, headlines in conn.execute("SELECT * FROM headlines"):
        if (
            day in wanted
            and version == headline_version(commodity)
            and len(json.loads(headlines)) < MIN_HEADLINES
        ):
            too_few.add((commodity, day))
    total = len(wanted) * len(QUERIES)
    return {
        "planned": total,
        "scored": len(scored),
        "too_few_headlines": len(too_few - scored),
        "not_collected": total - len(scored | too_few),
        "unparseable_answers": int((scores[scores["day"].isin(wanted)]["reasoning"] == "Parse error").sum()),
    }
