"""The historical test: no hindsight, correct arithmetic, and no edge found in noise."""

import json
from datetime import datetime, time, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

import clock
import config
import data.database as database
from backtest import collect, evaluate, quick, replay, report, settings
from scrapers.gdelt_scraper import clean_title, parse_json
from signals.signal_generator import ETF_PROXIES

COMMODITIES = list(ETF_PROXIES)


def make_market(n_days, seed=0, volatility=0.015):
    """Random prices. Returns opens, closes and the tradable days."""
    rng = np.random.default_rng(seed)
    index = [d.date().isoformat() for d in pd.bdate_range("2025-02-03", periods=n_days + 40)]
    moves = rng.normal(0, volatility, (len(index), 4)) + rng.normal(0, 0.005, (len(index), 1))
    opens = pd.DataFrame(100 * np.cumprod(1 + moves, axis=0), index=index, columns=COMMODITIES)
    return opens, opens.copy(), index[30:-1][:n_days]


def make_samples(opens, days):
    """Prices at the open of each day only."""
    return {day: [(replay._utc(day, time(9, 30)),
                   {ETF_PROXIES[c]: opens.loc[day, c] for c in COMMODITIES})] for day in days}


def make_scores(opens, days, skill, seed=1):
    """Calls that match the next day's direction with probability `skill`."""
    rng = np.random.default_rng(seed)
    nxt = opens.shift(-1) / opens - 1
    rows = []
    for day in days:
        for commodity in COMMODITIES:
            up = nxt.loc[day, commodity] > 0
            if rng.random() > skill:
                up = not up
            rows.append((commodity, day, "bullish" if up else "bearish",
                         round(rng.uniform(0.62, 0.79), 2), "r", 10))
    return pd.DataFrame(
        rows, columns=["commodity", "day", "sentiment", "confidence", "reasoning", "headline_count"])


@pytest.fixture
def fast(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "BOOTSTRAP_SAMPLES", 100)
    monkeypatch.setattr(settings, "COSTS_TO_COMPARE", (settings.COST_PER_SIDE,))
    monkeypatch.setattr(evaluate, "replay", lambda *args: replay.replay(*args, tmp_path / "r.db"))


# --- no hindsight ---

def test_window_ends_before_the_open_in_summer_and_winter():
    for day, hour in (("2025-07-15", 13), ("2025-12-15", 14)):  # 09:00 ET in UTC
        start, end = collect.headline_window(day)
        assert end == datetime.fromisoformat(day).replace(hour=hour, tzinfo=timezone.utc)
        assert (end - start).total_seconds() == 72 * 3600


def test_headlines_outside_the_window_are_dropped():
    start, end = collect.headline_window("2025-07-15")
    def article(title, seen):
        return {"title": title, "seendate": seen, "domain": "d"}
    kept = collect.clean_headlines([
        article("early", "20250712T120000Z"),
        article("in", "20250714T120000Z"),
        article("in", "20250714T110000Z"),
        article("latest", "20250715T130000Z"),
        article("future", "20250715T130001Z"),
        article("undated", ""),
    ], start, end)
    assert [h["headline"] for h in kept] == ["latest", "in"]


def test_todays_score_meets_only_the_next_open_and_trend_uses_only_the_past():
    opens, closes, days = make_market(80)
    day = days[50]
    scores = make_scores(opens, days, 0.5)
    before = evaluate.build_tables(scores, opens, closes, days)

    row = opens.index.get_loc(day)
    expected = opens.iloc[row + 1] / opens.iloc[row] - 1
    assert np.allclose(before["returns"].loc[day], expected)

    # Changing today's close and everything later must not change today's positions.
    closes = closes.copy()
    closes.iloc[row:] *= np.linspace(0.5, 3, len(closes) - row)[:, None]
    after = evaluate.build_tables(scores, opens, closes, days)
    for name in before["weights"]:
        pd.testing.assert_series_equal(before["weights"][name].loc[day],
                                       after["weights"][name].loc[day])


def test_the_last_priced_day_is_not_tested():
    opens, _, _ = make_market(10)
    assert opens.index[-1] not in collect.trading_days(opens)


# --- arithmetic ---

def test_benchmark_costs_by_hand():
    weights = np.array([[0.1], [0.1], [0.0], [0.1]])
    returns = np.array([[0.10], [-0.05], [0.50], [0.20]])
    daily = evaluate.simulate(weights, returns, 0.01)
    assert daily == pytest.approx([0.010 - 0.001, -0.005, -0.001, 0.020 - 0.001])


def test_drawdown_counts_a_loss_on_the_first_day():
    stats = evaluate.performance(np.array([-0.1, 0.05]), 1)
    assert stats["max_drawdown"] == pytest.approx(-0.1)


# --- replaying the live code ---

def run_replay(tmp_path, gold_prices, sentiments, cost=0.0):
    """One commodity, with a price at the open, noon and close of each day."""
    days = [d.date().isoformat() for d in pd.bdate_range("2025-03-03", periods=len(gold_prices) + 1)]
    opens = pd.DataFrame(100.0, index=days, columns=COMMODITIES)
    opens["Gold"] = [p[0] for p in gold_prices] + [gold_prices[-1][-1]]
    samples = {
        day: [(replay._utc(day, time(hour, 30)), {"GLD": price, "USO": 100.0, "UNG": 100.0, "COPX": 100.0})
              for hour, price in zip((9, 12, 15), prices)]
        for day, prices in zip(days, gold_prices)
    }
    scores = pd.DataFrame(
        [("Gold", day, s, 0.75, "r", 9) for day, s in zip(days, sentiments) if s],
        columns=["commodity", "day", "sentiment", "confidence", "reasoning", "headline_count"])
    return replay.replay(scores, opens, samples, days[:-1], cost, tmp_path / "replay.db")


def test_replay_buys_stops_out_and_cools_down(tmp_path):
    daily, stats, trades = run_replay(
        tmp_path,
        # Bought at 100, still held at 96, stopped at 94. The bullish view stays, but the
        # 24-hour cooldown blocks a new trade until 12:30 the next day, at 80.
        [(100, 96, 97), (95.5, 94, 93), (90, 80, 82)], ["bullish"] * 3)
    (trade,) = trades
    assert (trade["entry_price"], trade["exit_price"], trade["quantity"]) == (100, 94, 15)
    assert trade["exit_reason"] == "stop_loss"
    assert trade["opened_at"].startswith("2025-03-03T14:30")
    assert trade["closed_at"].startswith("2025-03-04T17:30")
    assert stats["open_positions"] == 1  # the second purchase
    shares = int(0.15 * (10000 - 90) / 80)
    assert stats["final_value"] == pytest.approx(10000 - 90 + shares * 2)
    assert np.prod(1 + daily) == pytest.approx(stats["final_value"] / 10000)


def test_replay_takes_profit_and_charges_costs(tmp_path):
    _, _, (trade,) = run_replay(tmp_path, [(100, 110, 110)], ["bullish"], cost=0.01)
    assert trade["entry_price"] == pytest.approx(101)
    assert trade["exit_price"] == pytest.approx(110 * 0.99)


def test_replay_stays_out_without_a_bullish_score(tmp_path):
    for sentiments in (["bearish", "bearish"], ["neutral", "neutral"], [None, None]):
        _, stats, trades = run_replay(tmp_path, [(100, 90, 120), (120, 90, 150)], sentiments)
        assert trades == [] and stats["final_value"] == 10000


def test_replay_lets_a_score_expire(tmp_path):
    # The score is made at 09:00 and the first chance to trade is 09:30.
    prices = [(100, 100, 100)]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config, "MAX_SENTIMENT_AGE_HOURS", 0.1)
        _, stats, _ = run_replay(tmp_path, prices, ["bullish"])
    assert stats["open_positions"] == 0


def test_replay_puts_the_clock_and_database_back(tmp_path):
    before = database.DB_PATH
    run_replay(tmp_path, [(100, 100, 100)], ["bullish"])
    assert database.DB_PATH == before
    assert abs(clock.now() - datetime.now(timezone.utc)).total_seconds() < 5
    assert database.get_open_positions() == []


def test_hourly_prices_are_scaled_across_a_split(services):
    # Raw hourly prices are twice the adjusted daily ones, as before a 2-for-1 split.
    conn = collect.connect()
    day = "2025-03-03"
    with conn:
        for at, price in (("14:30", 200), ("15:30", 210), ("20:30", 190), ("21:30", 999)):
            conn.execute("INSERT INTO hourly VALUES ('GLD', ?, ?, ?)",
                         (f"{day}T{at}:00+00:00", price, price))
    table = pd.DataFrame(100.0, index=[day], columns=COMMODITIES)
    samples, share = collect.load_samples(conn, table, table * 0.97)
    gold = [quotes["GLD"] for _, quotes in samples[day] if "GLD" in quotes]
    assert gold == pytest.approx([100, 105, 95, 97])  # after-hours price ignored
    assert share == 0.25


def test_gdelt_titles_are_tidied():
    assert clean_title("Copper up 1 . 39 % , says U . S . agency : report ( FT ) ") == \
        "Copper up 1.39%, says U.S. agency: report (FT)"
    assert clean_title("OPEC + cuts 1 , 000 barrels") == "OPEC + cuts 1,000 barrels"


# --- the main test ---

def test_real_skill_is_found(fast):
    opens, closes, days = make_market(250)
    result, _, _ = evaluate.evaluate(make_scores(opens, days, 0.62), opens, closes, make_samples(opens, days), days)
    assert result["p_value"] < 0.05
    assert result["hit_rate"] == pytest.approx(0.62, abs=0.05)


def test_noise_is_rarely_called_skill():
    # Sticky calls, as real sentiment has, on 200 random markets: about 5% may pass.
    false_alarms = 0
    for seed in range(200):
        rng = np.random.default_rng(seed)
        returns = rng.normal(0, 0.01, (120, 4)) + rng.normal(0, 0.01, (120, 1))
        calls = np.repeat(rng.choice([-0.7, 0, 0.7], (24, 4)), 5, axis=0)
        false_alarms += evaluate.shift_test(calls, returns)[1] < 0.05
    assert false_alarms <= 20


def test_a_rising_market_alone_is_not_skill():
    rng = np.random.default_rng(0)
    returns = rng.normal(0.01, 0.005, (150, 4))
    assert np.isnan(evaluate.shift_test(np.full((150, 4), 0.7), returns)[1])


def test_little_data_gives_no_conclusion(fast):
    opens, closes, days = make_market(30)
    result, _, _ = evaluate.evaluate(make_scores(opens, days, 1.0), opens, closes, make_samples(opens, days), days)
    assert "too little data" in result["verdict"]


# --- collecting ---

class FakeServices:
    def __init__(self, monkeypatch, tmp_path):
        self.gdelt_calls = self.llm_calls = 0
        self.gdelt_down = self.llm_down = False
        self.titles = 8
        monkeypatch.setattr(collect, "DB_PATH", tmp_path / "backtest.db")
        monkeypatch.setattr(collect, "SECONDS_BETWEEN_REQUESTS", 0)
        monkeypatch.setattr(collect, "RETRY_WAITS_SECONDS", (0,))
        monkeypatch.setattr(collect, "fetch_headlines", self.fetch)
        monkeypatch.setattr(collect, "query_ollama", self.ask)

    def fetch(self, query, start, end, max_records):
        self.gdelt_calls += 1
        if self.gdelt_down:
            raise ValueError("GDELT said: 'limit'")
        # `titles` headlines at 09:00 ET of each day in the range, newest first.
        stamps = [collect.headline_window(d.date().isoformat())[1]
                  for d in pd.date_range(start.date(), end.date())][::-1]
        return [{"title": f"{t:%d} {i}", "seendate": t.strftime("%Y%m%dT%H%M%SZ"), "domain": "d"}
                for t in stamps if start < t <= end for i in range(self.titles)][:max_records]

    def ask(self, prompt, system_prompt, timeout):
        self.llm_calls += 1
        return None if self.llm_down else json.dumps(
            {"sentiment": "bullish", "confidence": 0.7, "reasoning": "r", "key_factors": ["k"]})


@pytest.fixture
def services(monkeypatch, tmp_path):
    return FakeServices(monkeypatch, tmp_path)


DAYS = ["2025-03-03", "2025-03-04", "2025-03-05"]


def test_an_interrupted_run_resumes_without_repeating_work(services):
    conn = collect.connect()
    collect.collect(conn, DAYS[1:])
    assert (services.gdelt_calls, services.llm_calls) == (4, 8)  # one request per commodity
    services.llm_down = True
    with pytest.raises(collect.CollectionStopped):
        services.titles = 9
        collect.collect(conn, ["2025-03-06", "2025-03-07", *DAYS[1:]])
    services.llm_down = False
    calls = services.llm_calls
    collect.collect(conn, DAYS)
    assert services.llm_calls == calls + 4
    assert collect.coverage(conn, DAYS)["scored"] == 12


@pytest.mark.parametrize("per_day,limit", [(3, 250), (10, 250), (40, 250), (80, 250), (120, 250), (300, 250)])
def test_batches_match_one_request_per_day(services, monkeypatch, per_day, limit):
    """However much news there is, each day gets exactly what its own request would give."""
    rng = np.random.default_rng(per_day)
    first = datetime(2025, 2, 20, tzinfo=timezone.utc)
    stamps = sorted((first + timedelta(seconds=int(s) * 900)
                     for s in rng.integers(0, 24 * 96, 24 * per_day)), reverse=True)
    news = [{"title": f"t{i % (len(stamps) * 9 // 10)}", "domain": "d",
             "seendate": t.strftime("%Y%m%dT%H%M%SZ")} for i, t in enumerate(stamps)]
    requests_made = []

    def fetch(query, start, end, max_records):
        requests_made.append(end)
        if end - start > timedelta(days=4):
            end += timedelta(days=1)  # as GDELT really does for wide ranges
        low, high = (t.strftime("%Y%m%dT%H%M%SZ") for t in (start, end))
        return [a for a in news if low <= a["seendate"] <= high][:max_records]

    monkeypatch.setattr(collect, "fetch_headlines", fetch)
    conn = collect.connect()
    days = [d.date().isoformat() for d in pd.bdate_range("2025-02-25", "2025-03-14")]
    batched = {}
    source = collect.HeadlineSource()
    for day in reversed(days):
        batched[day] = collect._headlines_for(conn, source, "Gold", day, days)
    batches = len(requests_made)
    for day in days:
        start, end = collect.headline_window(day)
        alone = collect.clean_headlines(fetch("", start, end, limit), start, end)
        assert [h["published_at"] for h in batched[day]] == [h["published_at"] for h in alone]
        assert batched[day] == alone
    assert batches <= len(days) + 2  # at most one wasted request per batch size
    if per_day <= 10:
        assert batches <= 2


def test_random_refusals_are_ridden_out(services, monkeypatch):
    monkeypatch.setattr(collect, "RETRY_WAITS_SECONDS", (0,) * 50)
    answer, rng = services.fetch, np.random.default_rng(0)

    def flaky(*args):
        if rng.random() < 0.85:
            raise ValueError("GDELT said: 'Please limit requests'")
        return answer(*args)

    monkeypatch.setattr(collect, "fetch_headlines", flaky)
    conn = collect.connect()
    collect.collect(conn, DAYS)
    assert collect.coverage(conn, DAYS)["scored"] == 12


def test_outages_are_not_saved_as_results(services):
    conn = collect.connect()
    services.gdelt_down = True
    with pytest.raises(collect.CollectionStopped):
        collect.collect(conn, DAYS)
    assert collect.coverage(conn, DAYS)["not_collected"] == 12


def test_days_with_little_news_are_counted_not_scored(services):
    conn = collect.connect()
    services.titles = 1  # so three in each 72-hour window
    collect.collect(conn, DAYS)
    found = collect.coverage(conn, DAYS)
    assert (found["too_few_headlines"], found["scored"], services.llm_calls) == (12, 0, 0)


def test_scores_from_another_prompt_are_ignored(services, monkeypatch):
    conn = collect.connect()
    collect.collect(conn, DAYS)
    monkeypatch.setattr(collect, "SYSTEM_PROMPT", "a different prompt")
    assert collect.load_scores(conn).empty


def test_gdelt_answers_with_broken_json_are_still_read():
    good = r'{"articles": [{"title": "A \"quoted\" caf\u00e9 \\ C:\\dir", "url": "u"}]}'
    assert parse_json(good) == json.loads(good)
    broken = r'{"articles": [{"title": "Oil \up 3\% \"now\" C:\\dir' + "\t\x01" + '"}]}'
    with pytest.raises(ValueError):
        json.loads(broken)
    assert parse_json(broken)["articles"][0]["title"] == 'Oil \\up 3\\% "now" C:\\dir\t\x01'
    # The headline that made all of GDELT's oil news for 5 May 2025 unreadable.
    real = r'{"articles": [{"title": "Crude Oil Price Drops Below \ $60 , Sparking Concerns"}]}'
    title = parse_json(real)["articles"][0]["title"]
    assert clean_title(title) == "Crude Oil Price Drops Below $60, Sparking Concerns"
    with pytest.raises(ValueError):
        parse_json("Please limit requests to one every 5 seconds")


def test_unreadable_answers_are_scored_again(services, monkeypatch):
    conn = collect.connect()
    monkeypatch.setattr(collect, "query_ollama", lambda *args, **kwargs: "nonsense")
    collect.collect(conn, DAYS)
    assert collect.coverage(conn, DAYS)["unparseable_answers"] == 12
    monkeypatch.setattr(collect, "query_ollama", services.ask)
    calls = services.gdelt_calls
    collect.collect(conn, DAYS)
    found = collect.coverage(conn, DAYS)
    assert (found["scored"], found["unparseable_answers"]) == (12, 0)
    assert services.gdelt_calls == calls  # the saved headlines were reused


def test_replay_does_not_leave_files_open(tmp_path):
    resource = pytest.importorskip("resource")
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, hard))
    try:
        run_replay(tmp_path, [(100, 101, 102)] * 40, ["bullish"] * 40)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_status_shows_progress_without_changing_anything(services, capsys, monkeypatch):
    conn = collect.connect()
    opens, _, _ = make_market(5)
    monkeypatch.setattr(collect, "load_prices", lambda _: (opens.iloc[:4], None))
    quick.show_status()
    collect.collect(conn, list(opens.index[:1]))
    capsys.readouterr()
    quick.show_status()
    out = capsys.readouterr().out
    assert "33.3%  (4 of 12)" in out and "Copper" in out


def test_quick_check_reports_what_is_down(services, capsys, monkeypatch):
    monkeypatch.setattr(quick, "check_ollama", lambda: True)
    monkeypatch.setattr(quick, "_yahoo", lambda: "GLD last traded at $1.00")
    monkeypatch.setattr(quick, "fetch_headlines", services.fetch)
    monkeypatch.setattr(quick.time, "sleep", lambda _: None)
    assert quick.quick_check() and "ALL GOOD" in capsys.readouterr().out
    services.gdelt_down = True
    assert not quick.quick_check()
    assert "NOT READY: GDELT" in capsys.readouterr().out
    assert not collect.DB_PATH.exists()


# --- report ---

def test_report_files_and_readme(fast, monkeypatch, tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text("before\n<!-- backtest:start -->\nSTALE\n<!-- backtest:end -->\nafter\n")
    monkeypatch.setattr(report, "README", readme)
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")
    opens, closes, days = make_market(100)
    result, daily, trades = evaluate.evaluate(make_scores(opens, days, 0.5), opens, closes, make_samples(opens, days), days)
    result["hourly_share"] = 0.0
    result["coverage"] = {"planned": 440, "scored": 400, "too_few_headlines": 0,
                          "not_collected": 40, "unparseable_answers": 0}
    report.write_results(result, daily, trades)
    report.write_results(result, daily, trades)

    text = readme.read_text()
    assert text.startswith("before\n") and text.endswith("after\n") and "STALE" not in text
    assert text.count("**Result:**") == 1 and "Partial run" in text
    assert {p.name for p in (tmp_path / "results").iterdir()} == {
        "report.md", "summary.json", "daily_returns.csv", "trades.csv", "returns.png"}
    json.loads((tmp_path / "results" / "summary.json").read_text())
