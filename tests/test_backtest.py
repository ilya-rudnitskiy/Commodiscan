"""The historical test: no hindsight, correct arithmetic, and no edge found in noise."""

import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from backtest import collect, evaluate, report, settings
from signals.signal_generator import ETF_PROXIES

COMMODITIES = list(ETF_PROXIES)


def make_market(n_days, seed=0, volatility=0.015):
    """Random prices. Returns opens, closes and the tradable days."""
    rng = np.random.default_rng(seed)
    index = [d.date().isoformat() for d in pd.bdate_range("2025-02-03", periods=n_days + 40)]
    moves = rng.normal(0, volatility, (len(index), 4)) + rng.normal(0, 0.005, (len(index), 1))
    opens = pd.DataFrame(100 * np.cumprod(1 + moves, axis=0), index=index, columns=COMMODITIES)
    return opens, opens.copy(), index[30:-1][:n_days]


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
def quick(monkeypatch):
    monkeypatch.setattr(settings, "BOOTSTRAP_SAMPLES", 100)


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

def test_simulation_by_hand():
    weights = np.array([[0.1], [0.1], [0.0], [0.1]])
    returns = np.array([[0.10], [-0.05], [0.50], [0.20]])
    daily, _, trades = evaluate.simulate(weights, returns, np.ones((4, 1), bool), 0.01)
    # Buy (0.1 x 1%), hold, sell, then buy again and sell on the final day.
    assert daily == pytest.approx([0.010 - 0.001, -0.005, -0.001, 0.020 - 0.002])
    assert trades == 2


def test_days_without_a_score_are_not_traded():
    traded = np.array([[True], [False], [True]])
    daily, _, trades = evaluate.simulate(np.full((3, 1), 0.1), np.full((3, 1), 0.1), traded, 0)
    assert daily == pytest.approx([0.01, 0, 0.01])
    assert trades == 1


def test_drawdown_counts_a_loss_on_the_first_day():
    stats = evaluate.performance(np.array([-0.1, 0.05]), np.ones((2, 1)), 1)
    assert stats["max_drawdown"] == pytest.approx(-0.1)


def test_bearish_and_weak_calls_hold_nothing():
    opens, closes, days = make_market(5)
    rows = [(c, days[0], s, conf, "r", 9) for c, (s, conf) in zip(
        COMMODITIES, [("bearish", 0.75), ("bullish", 0.60), ("bullish", 0.62), ("bullish", 0.75)])]
    scores = pd.DataFrame(rows, columns=["commodity", "day", "sentiment", "confidence",
                                         "reasoning", "headline_count"])
    weights = evaluate.build_tables(scores, opens, closes, days)["weights"]["CommodiScan"]
    assert list(weights.loc[days[0]]) == pytest.approx([0, 0, 0.12, 0.15])


# --- the main test ---

def test_real_skill_is_found(quick):
    opens, closes, days = make_market(250)
    result, _ = evaluate.evaluate(make_scores(opens, days, 0.62), opens, closes, days)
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


def test_little_data_gives_no_conclusion(quick):
    opens, closes, days = make_market(30)
    result, _ = evaluate.evaluate(make_scores(opens, days, 1.0), opens, closes, days)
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
        return [{"title": f"t{i}", "seendate": end.strftime("%Y%m%dT%H%M%SZ"), "domain": "d"}
                for i in range(self.titles)]

    def ask(self, prompt, system_prompt):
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
    assert (services.gdelt_calls, services.llm_calls) == (8, 8)
    services.llm_down = True
    with pytest.raises(collect.CollectionStopped):
        services.titles = 9
        collect.collect(conn, ["2025-03-06", "2025-03-07", *DAYS[1:]])
    services.llm_down = False
    calls = services.llm_calls
    collect.collect(conn, DAYS)
    assert services.llm_calls == calls + 4
    assert collect.coverage(conn, DAYS)["scored"] == 12


def test_outages_are_not_saved_as_results(services):
    conn = collect.connect()
    services.gdelt_down = True
    with pytest.raises(collect.CollectionStopped):
        collect.collect(conn, DAYS)
    assert collect.coverage(conn, DAYS)["not_collected"] == 12


def test_days_with_little_news_are_counted_not_scored(services):
    conn = collect.connect()
    services.titles = 2
    collect.collect(conn, DAYS)
    found = collect.coverage(conn, DAYS)
    assert (found["too_few_headlines"], found["scored"], services.llm_calls) == (12, 0, 0)


def test_scores_from_another_prompt_are_ignored(services, monkeypatch):
    conn = collect.connect()
    collect.collect(conn, DAYS)
    monkeypatch.setattr(collect, "SYSTEM_PROMPT", "a different prompt")
    assert collect.load_scores(conn).empty


# --- report ---

def test_report_files_and_readme(quick, monkeypatch, tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text("before\n<!-- backtest:start -->\nSTALE\n<!-- backtest:end -->\nafter\n")
    monkeypatch.setattr(report, "README", readme)
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")
    opens, closes, days = make_market(100)
    result, daily = evaluate.evaluate(make_scores(opens, days, 0.5), opens, closes, days)
    result["coverage"] = {"planned": 440, "scored": 400, "too_few_headlines": 0,
                          "not_collected": 40, "unparseable_answers": 0}
    report.write_results(result, daily)
    report.write_results(result, daily)

    text = readme.read_text()
    assert text.startswith("before\n") and text.endswith("after\n") and "STALE" not in text
    assert text.count("**Result:**") == 1 and "Partial run" in text
    assert {p.name for p in (tmp_path / "results").iterdir()} == {
        "report.md", "summary.json", "daily_returns.csv", "returns.png"}
    json.loads((tmp_path / "results" / "summary.json").read_text())
