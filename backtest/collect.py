"""Collects past prices and headlines and scores them. Everything is cached, so it resumes."""

import hashlib
import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from datetime import time as dt_time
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
    clean_title,
    fetch_headlines,
    parse_seendate,
)
from signals.signal_generator import ETF_PROXIES

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "backtest.db"
EASTERN = ZoneInfo("America/New_York")
QUERIES = dict(SEARCH_TERMS.values())  # commodity -> GDELT query
# GDELT refuses requests at random, whatever the pace, and often accepts the same one
# moments later. So retry steadily for a few minutes, then once a minute for half an hour.
RETRY_WAITS_SECONDS = (6,) * 30 + (60,) * 30
REFUSALS_BETWEEN_MESSAGES = 3
OLLAMA_TIMEOUT_SECONDS = 240  # loading the model can take minutes when memory is short
BATCH_DAYS = (30, 7, 1)  # days per request, shrunk for commodities with a lot of news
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
        CREATE TABLE IF NOT EXISTS hourly (
            ticker TEXT, time TEXT, open REAL, close REAL, PRIMARY KEY (ticker, time));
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
        _update_hourly(conn, ticker, today)


def _update_hourly(conn, ticker, today):
    # Yahoo only serves the last 730 days of hourly prices, so older ones are kept.
    start = max(settings.START_DATE, today - timedelta(days=729))
    try:
        history = yf.Ticker(ticker).history(
            start=start.isoformat(), end=today.isoformat(), interval="1h", auto_adjust=False
        )
    except Exception as e:
        print(f"Could not download hourly {ticker} prices: {e}")
        return
    if len(history):
        history = history.dropna(subset=["Open", "Close"])
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO hourly VALUES (?, ?, ?, ?)",
            [
                (ticker, index.tz_convert("UTC").isoformat(), float(row.Open), float(row.Close))
                for index, row in history.iterrows()
            ],
        )


def load_samples(conn, opens, closes):
    """Prices through each day: {day: [(utc time, {ticker: price}), ...]}.

    Each day has its open, the start of every later hour and the close. Hourly prices are
    scaled to the adjusted daily open, so splits and dividends do not look like price moves.
    Days without hourly prices fall back to just the open and the close.
    """
    frame = pd.read_sql("SELECT * FROM hourly ORDER BY time", conn)
    frame["time"] = pd.to_datetime(frame["time"], utc=True, format="ISO8601")
    local = frame["time"].dt.tz_convert(EASTERN)
    frame["day"] = local.dt.date.astype(str)
    minutes = local.dt.hour * 60 + local.dt.minute
    frame = frame[(minutes >= 9 * 60 + 30) & (minutes < 16 * 60)]

    samples = {day: {} for day in opens.index}
    hourly_days = 0
    grouped = {key: group for key, group in frame.groupby(["day", "ticker"])}
    for day in opens.index:
        date = datetime.fromisoformat(day).date()
        opening, closing = (
            datetime.combine(date, dt_time(*at), tzinfo=EASTERN).astimezone(timezone.utc)
            for at in ((9, 30), (15, 59))
        )
        for commodity, ticker in ETF_PROXIES.items():
            first, last = opens.loc[day, commodity], closes.loc[day, commodity]
            samples[day].setdefault(opening, {})[ticker] = float(first)
            bars = grouped.get((day, ticker))
            if bars is not None:
                scale = first / bars["open"].iloc[0]
                for bar in bars.iloc[1:].itertuples():
                    samples[day].setdefault(bar.time.to_pydatetime(), {})[ticker] = float(
                        bar.open * scale)
                hourly_days += 1
            samples[day].setdefault(closing, {})[ticker] = float(last)
    share = hourly_days / (len(opens.index) * len(ETF_PROXIES)) if len(opens.index) else 0.0
    return {day: sorted(quotes.items()) for day, quotes in samples.items()}, share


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
        title = clean_title(article.get("title"))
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


def split_by_day(articles, days, requested_from):
    """Share one answer (newest first) among the days it fully covers.

    GDELT cuts an answer off at GDELT_MAX_RECORDS. After that, a day only counts as covered
    if the answer reaches back past its whole window, or already holds the HEADLINE_LIMIT
    newest headlines for it. Either way each day gets what a request of its own would give.

    For wide date ranges GDELT also adds up to a day of articles after the requested end.
    clean_headlines drops them, but with a lot of news they can fill the whole answer, in
    which case no day is covered.
    """
    reaches_back_to = requested_from.strftime("%Y%m%dT%H%M%SZ")
    if len(articles) >= settings.GDELT_MAX_RECORDS:
        # Cut off: some articles with the oldest timestamp may be missing, so stop after it.
        reaches_back_to = min(a.get("seendate") or "9" for a in articles) + "+"
    found = {}
    for day in sorted(days, reverse=True):
        start, end = headline_window(day)
        headlines = clean_headlines(articles, start, end)
        if (
            start.strftime("%Y%m%dT%H%M%SZ") >= reaches_back_to
            or len(headlines) == HEADLINE_LIMIT
            and re.sub("[-:]", "", headlines[-1]["published_at"]) >= reaches_back_to
        ):
            found[day] = headlines
        else:
            break
    return found


class HeadlineSource:
    def __init__(self):
        self._last_request = 0.0
        self._batch = {}  # commodity -> position in BATCH_DAYS

    def get(self, commodity, days):
        """Headlines for the newest of `days`, and for as many earlier ones as one request covers."""
        newest = max(days)
        while True:
            size = BATCH_DAYS[self._batch.get(commodity, 0)]
            earliest = datetime.fromisoformat(newest) - timedelta(days=size)
            batch = [d for d in days if datetime.fromisoformat(d) > earliest]
            start, end = headline_window(min(batch))[0], headline_window(newest)[1]
            articles = self._request(commodity, start, end)
            if articles is None:
                return {}
            found = split_by_day(articles, days, start)
            shrinkable = size != BATCH_DAYS[-1]
            if len(found) == 1 and len(batch) > 1 and shrinkable:
                # Too much news for this range: a shorter one avoids GDELT's extra day.
                self._batch[commodity] = self._batch.get(commodity, 0) + 1
            if found:
                print(f"  GDELT: {commodity} headlines for {len(found)} day(s) up to {newest}",
                      flush=True)
                return found
            if not shrinkable:
                print(f"  {commodity} {newest}: GDELT's answer did not cover the day", flush=True)
                return {}
            self._batch[commodity] = self._batch.get(commodity, 0) + 1

    def _request(self, commodity, start, end):
        """The raw articles, newest first, or None if GDELT keeps refusing."""
        refusals = 0
        print(f"  Asking GDELT for {commodity} headlines up to {end:%Y-%m-%d}...", flush=True)
        for wait in (*RETRY_WAITS_SECONDS, None):
            pause = SECONDS_BETWEEN_REQUESTS - (time.monotonic() - self._last_request)
            time.sleep(max(0.0, pause))
            try:
                return fetch_headlines(QUERIES[commodity], start, end, settings.GDELT_MAX_RECORDS)
            except (requests.exceptions.RequestException, ValueError) as e:
                error = e
            finally:
                self._last_request = time.monotonic()
            refusals += 1
            if refusals % REFUSALS_BETWEEN_MESSAGES == 0:
                print(f"  GDELT has refused {refusals} times (normal), still trying...", flush=True)
            if wait is not None:
                time.sleep(wait)
        print(f"  {commodity} {end:%Y-%m-%d}: no answer from GDELT ({error})", flush=True)
        return None


def _headlines_for(conn, source, commodity, day, days):
    version = headline_version(commodity)
    saved = {
        d: headlines
        for d, headlines in conn.execute(
            "SELECT day, headlines FROM headlines WHERE commodity = ? AND version = ?",
            (commodity, version),
        )
    }
    if day not in saved:
        # Days are scored newest first, so this one and the earlier ones are still needed.
        found = source.get(commodity, [d for d in days if d <= day and d not in saved])
        with conn:
            conn.executemany(
                "INSERT INTO headlines VALUES (?, ?, ?, ?)",
                [(commodity, d, version, json.dumps(h)) for d, h in found.items()],
            )
        return found.get(day)
    return json.loads(saved[day])


def _score(commodity, headlines):
    system_prompt, user_prompt = build_commodity_prompt(commodity, headlines)
    for _ in range(2):
        raw = query_ollama(user_prompt, system_prompt, timeout=OLLAMA_TIMEOUT_SECONDS)
        if raw is not None:
            return parse_llm_response(raw, commodity)
    return None


def collect(conn, days):
    """Score every commodity on every day, newest first. Raises CollectionStopped if a
    service keeps failing; whatever was collected until then is kept."""
    # Give answers that could not be read another chance: the parser may have improved.
    with conn:
        conn.execute("DELETE FROM scores WHERE reasoning = 'Parse error'")

    source = HeadlineSource()
    failures = 0
    started = time.monotonic()
    done_now = 0

    for number, day in enumerate(sorted(days, reverse=True), start=1):
        new = 0
        for commodity in QUERIES:
            key = (commodity, day, score_version(commodity))
            if conn.execute(
                "SELECT 1 FROM scores WHERE commodity = ? AND day = ? AND version = ?", key
            ).fetchone():
                continue

            headlines = _headlines_for(conn, source, commodity, day, days)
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
            new += 1
            print(f"  {day} {commodity}: {result['sentiment']} {result['confidence']:.2f}", flush=True)
            with conn:
                conn.execute(
                    "INSERT INTO scores VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (*key, result["sentiment"], result["confidence"], result["reasoning"],
                     len(headlines)),
                )
        if new:
            done_now += 1
            left = (time.monotonic() - started) / done_now * (len(days) - number) / 3600
            print(f"[{number}/{len(days)} days, about {left:.1f}h left]", flush=True)


def load_scores(conn):
    frame = pd.read_sql("SELECT * FROM scores ORDER BY rowid", conn)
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
