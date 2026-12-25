"""Entry, exit, trade history, freshness and broker behaviour."""

import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

import broker.ibkr_bridge as ibkr
import config
import data.database as database
import scheduler.main as scheduler
from broker.ibkr_bridge import IBKRBridge
from scrapers import gdelt_scraper
from signals.approval import present_and_approve_signals
from signals.performance import summarise_trades
from signals.portfolio import close_position, get_portfolio_state, open_position
from signals.position_monitor import check_exit_conditions
from signals.signal_generator import generate_signals
from tests.fake_tws import FakeTWS


def add_sentiment(commodity="Gold", sentiment="bullish", confidence=0.75, hours_old=0):
    database.insert_sentiment_result(
        commodity, "X", dict(sentiment=sentiment, confidence=confidence,
                             reasoning="r", key_factors=["k"]), 10)
    analysed_at = (datetime.now(timezone.utc) - timedelta(hours=hours_old)).isoformat()
    with database.get_connection() as conn:
        conn.execute("UPDATE sentiment_results SET analysed_at = ? WHERE id = "
                     "(SELECT MAX(id) FROM sentiment_results)", (analysed_at,))


@pytest.fixture
def price(monkeypatch):
    current = {"value": 100.0}
    monkeypatch.setattr(IBKRBridge, "get_etf_price", lambda self, ticker: current["value"])
    return current


@pytest.fixture
def tws(monkeypatch):
    servers = []

    def start(**kwargs):
        server = FakeTWS(**kwargs)
        servers.append(server)
        monkeypatch.setattr(ibkr, "IBKR_PORT", server.port)
        monkeypatch.setattr(config, "BROKER_MODE", config.PAPER)
        monkeypatch.setattr(ibkr, "ORDER_FILL_TIMEOUT_SECONDS", 2)
        monkeypatch.setattr(ibkr, "ORDER_CANCEL_TIMEOUT_SECONDS", 2)
        return server

    yield start
    for server in servers:
        server.close()
        assert server.errors == []


def in_worker_thread(func):
    """Run func the way APScheduler does: in a thread with no event loop."""
    result = {}

    def target():
        try:
            result["value"] = func()
        except BaseException as e:
            result["error"] = e

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(60)
    assert not thread.is_alive()
    if "error" in result:
        raise result["error"]
    return result["value"]


# --- 1. long-only ---

def test_bearish_sentiment_does_not_trade():
    add_sentiment(sentiment="bearish")
    assert generate_signals() == []


def test_sell_signal_can_never_open_a_position(price):
    add_sentiment()
    signal = {**generate_signals()[0], "action": "SELL"}
    with pytest.raises(ValueError):
        present_and_approve_signals([signal], auto_approve=True)
    assert get_portfolio_state()["positions"] == []


# --- 2. trade history ---

@pytest.mark.parametrize("exit_price,reason,pnl", [(110.0, "take_profit", 150.0),
                                                   (94.0, "stop_loss", -90.0)])
def test_round_trip_is_recorded(price, exit_price, reason, pnl):
    add_sentiment()
    present_and_approve_signals(generate_signals(), auto_approve=True)
    price["value"] = exit_price
    check_exit_conditions()

    (trade,) = database.get_trades()
    assert (trade["entry_price"], trade["exit_price"]) == (100.0, exit_price)
    assert (trade["quantity"], trade["exit_reason"]) == (15, reason)
    assert trade["pnl_usd"] == pytest.approx(pnl)
    state = get_portfolio_state()
    assert state["positions"] == []
    assert state["cash"] == pytest.approx(10000 + pnl)


def test_position_is_held_between_the_limits(price):
    add_sentiment()
    present_and_approve_signals(generate_signals(), auto_approve=True)
    price["value"] = 104.0
    assert check_exit_conditions() == []
    assert database.get_trades() == []


def test_partial_exit_keeps_the_rest_open():
    open_position("Gold", "GLD", 100.0, 15, 1500.0)
    close_position("Gold", 110.0, "take_profit", quantity=5)
    assert get_portfolio_state()["positions"][0]["quantity"] == 10
    assert get_portfolio_state()["cash"] == pytest.approx(8500 + 550)
    with pytest.raises(ValueError):
        close_position("Gold", 110.0, "take_profit", quantity=11)


def test_summary():
    assert summarise_trades([])["win_rate_pct"] is None
    result = summarise_trades([{"pnl_usd": 150, "pnl_pct": 10}, {"pnl_usd": -90, "pnl_pct": -6}])
    assert (result["win_rate_pct"], result["total_pnl_usd"]) == (50.0, 60)


# --- 3 and 4. paper trading through (fake) TWS, from a scheduler-style thread ---

def test_paper_round_trip_from_worker_thread(tws):
    server = tws()
    add_sentiment()
    signals = generate_signals()
    summary = in_worker_thread(lambda: present_and_approve_signals(signals, auto_approve=True))
    assert summary["approved_count"] == 1
    assert server.holdings == {"GLD": 15}

    server.price = 110.0
    in_worker_thread(check_exit_conditions)
    assert [o[1:4] for o in server.orders] == [("GLD", "BUY", 15), ("GLD", "SELL", 15)]
    assert server.holdings == {"GLD": 0}
    assert database.get_trades()[0]["pnl_usd"] == pytest.approx(150)


def place(server_factory, behaviour):
    server = server_factory(behaviour=behaviour)
    bridge = IBKRBridge()

    def run():
        assert bridge.connect()
        try:
            return bridge.place_market_order("GLD", "BUY", 10)
        finally:
            bridge.disconnect()

    return server, in_worker_thread(run)


def test_unfilled_order_is_cancelled(tws):
    server, result = place(tws, "never")
    assert result is None
    assert len(server.cancelled) == 1


def test_partial_fill_is_recorded_as_what_filled(tws):
    server, result = place(tws, "partial")
    assert (result["quantity"], result["fill_price"]) == (2, 100.0)
    assert len(server.cancelled) == 1


def test_unconfirmed_cancel_is_not_reported_as_filled(tws):
    _, result = place(tws, "stuck")
    assert result is None


def test_refuses_a_live_account(tws):
    tws(account="U12345")
    assert in_worker_thread(lambda: IBKRBridge().connect()) is False


def test_does_not_buy_what_the_broker_already_holds(tws):
    server = tws(holdings={"GLD": 5})
    add_sentiment()
    signals = generate_signals()
    in_worker_thread(lambda: present_and_approve_signals(signals, auto_approve=True))
    assert server.orders == []


def test_does_not_sell_shares_the_broker_does_not_hold(tws):
    server = tws(price=110.0)
    open_position("Gold", "GLD", 100.0, 15, 1500.0)
    in_worker_thread(check_exit_conditions)
    assert server.orders == []
    assert len(get_portfolio_state()["positions"]) == 1


# --- 5. unattended scheduler ---

def test_scheduler_job_never_asks_for_input(price):
    add_sentiment()
    with patch.object(scheduler, "market_is_open", return_value=True), \
            patch("builtins.input", side_effect=AssertionError("prompted")):
        scheduler.generate_and_approve_signals()
    assert len(get_portfolio_state()["positions"]) == 1


def test_auto_approve_off_records_without_trading(price, monkeypatch):
    monkeypatch.setattr(config, "AUTO_APPROVE", False)
    add_sentiment()
    with patch.object(scheduler, "market_is_open", return_value=True):
        scheduler.generate_and_approve_signals()
    assert get_portfolio_state()["positions"] == []
    with database.get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1


def test_no_trades_while_the_market_is_closed(price):
    add_sentiment()
    with patch.object(scheduler, "market_is_open", return_value=False):
        scheduler.generate_and_approve_signals()
    assert get_portfolio_state()["positions"] == []


def test_batch_of_signals_stays_within_portfolio_limits(price):
    for commodity in ("WTI Crude Oil", "Natural Gas", "Gold", "Copper"):
        add_sentiment(commodity, confidence=0.95)
    present_and_approve_signals(generate_signals(), auto_approve=True)
    assert get_portfolio_state()["deployment_pct"] <= 60


# --- 6. freshness ---

@pytest.mark.parametrize("hours_old,expected", [(23, 1), (25, 0)])
def test_old_sentiment_does_not_trade(hours_old, expected):
    add_sentiment(hours_old=hours_old)
    assert len(generate_signals()) == expected


def test_old_headlines_are_not_analysed():
    now = datetime.now(timezone.utc)
    for hours in (1, 100):
        published = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        database.insert_headline("Gold", f"{hours}h", "s", f"u{hours}", published, "now")
    recent = database.get_last_headlines("Gold", max_age_hours=72)
    assert [h["headline"] for h in recent] == ["1h"]


def test_gdelt_headlines_are_stored_once(monkeypatch):
    articles = [
        {"url": "http://a", "title": "Gold up", "seendate": "20261225T143000Z", "domain": "a"},
        {"url": "http://b", "title": "Gold up", "seendate": "20261225T150000Z", "domain": "b"},
        {"url": "http://c", "title": "Bad date", "seendate": "", "domain": "c"},
    ]
    monkeypatch.setattr(gdelt_scraper, "SECONDS_BETWEEN_REQUESTS", 0)
    monkeypatch.setattr(gdelt_scraper, "fetch_headlines",
                        lambda query: articles if "gold" in query else [])
    gdelt_scraper.main()
    gdelt_scraper.main()
    (stored,) = database.get_last_headlines("Gold")
    assert stored["published_at"] == "2026-12-25T14:30:00Z"


def test_one_news_source_failing_is_tolerated(monkeypatch):
    def fail():
        raise SystemExit("no key")

    monkeypatch.setattr(scheduler, "run_newsapi_scraper", fail)
    monkeypatch.setattr(scheduler, "run_gdelt_scraper", lambda: None)
    scheduler.run_news_scraper()
    monkeypatch.setattr(scheduler, "run_gdelt_scraper", fail)
    with pytest.raises(RuntimeError):
        scheduler.run_news_scraper()
