"""Replays the live trading code over the past.

Nothing about the strategy is written here. The signals, sizing, limits, approval,
stop-loss, take-profit, cooldown and record keeping are the modules the live scheduler
runs. Only the clock, the price feed and the database file are swapped, so the trades end
up in data/replay.db exactly as live ones would.
"""

import contextlib
import io
import sys
from collections import Counter
from datetime import datetime, timezone
from unittest.mock import patch

import pandas as pd

import broker.ibkr_bridge as ibkr
import clock
import config
import data.database as database
from backtest import settings
from backtest.collect import DB_PATH as BACKTEST_DB
from backtest.collect import EASTERN
from signals.approval import present_and_approve_signals
from signals.portfolio import STARTING_CAPITAL, get_portfolio_state
from signals.position_monitor import check_exit_conditions
from signals.signal_generator import ETF_PROXIES, generate_signals

REPLAY_DB = BACKTEST_DB.with_name("replay.db")


def _utc(day, at):
    return datetime.combine(
        datetime.fromisoformat(day).date(), at, tzinfo=EASTERN
    ).astimezone(timezone.utc)


def _cycle():
    """What the live scheduler does every few minutes while the market is open."""
    check_exit_conditions()
    signals = generate_signals()
    if signals:
        present_and_approve_signals(signals, auto_approve=True)


def replay(scores, opens, samples, days, cost_per_side, db_path=REPLAY_DB):
    """Trade `days` with the live code.

    samples: {day: [(utc time, {ETF ticker: price}), ...]}, starting at the open.
    Returns (daily returns, statistics, closed trades). Day d runs from its open to the
    next open, like the benchmarks.
    """
    for old in (db_path, db_path.with_name(db_path.name + "-journal")):
        old.unlink(missing_ok=True)

    now = {"time": None}
    prices = {}
    by_day = {day: group for day, group in scores.groupby("day")}
    values, invested = [], []
    screen = sys.stdout  # the live code prints a lot; only progress is shown

    def value_at_open(day):
        state = get_portfolio_state()
        return state["cash"] + sum(
            p["quantity"] * opens.loc[day, p["commodity"]] for p in state["positions"]
        )

    with (
        patch.object(clock, "now", lambda: now["time"]),
        patch.object(database, "DB_PATH", db_path),
        patch.object(config, "BROKER_MODE", config.SIMULATION),
        patch.object(config, "SIMULATED_COST_PER_SIDE", cost_per_side),
        patch.object(ibkr, "latest_market_price", prices.get),
        contextlib.redirect_stdout(io.StringIO()),
    ):
        database.init_db()
        for number, day in enumerate(days, start=1):
            if number % 50 == 0 or number == len(days):
                print(f"\r    day {number} of {len(days)}", end="", file=screen, flush=True)
            values.append(value_at_open(day))

            now["time"] = _utc(day, settings.DECISION_TIME_ET)
            for row in by_day.get(day, pd.DataFrame()).itertuples():
                database.insert_sentiment_result(
                    row.commodity,
                    ETF_PROXIES[row.commodity],
                    {"sentiment": row.sentiment, "confidence": row.confidence,
                     "reasoning": row.reasoning, "key_factors": []},
                    row.headline_count,
                )

            for time, quotes in samples[day]:
                now["time"] = time
                prices.clear()
                prices.update(quotes)
                _cycle()
            invested.append(get_portfolio_state()["deployment_pct"] / 100)

        values.append(value_at_open(opens.index[opens.index.get_loc(days[-1]) + 1]))
        trades = database.get_trades()
        still_open = len(get_portfolio_state()["positions"])

    print()
    returns = pd.Series(values).pct_change().iloc[1:].to_numpy()
    wins = sum(t["pnl_usd"] > 0 for t in trades)
    statistics = {
        "starting_capital": STARTING_CAPITAL,
        "final_value": float(values[-1]),
        "closed_trades": len(trades),
        "open_positions": still_open,
        "win_rate": wins / len(trades) if trades else float("nan"),
        "average_trade": (
            sum(t["pnl_pct"] for t in trades) / len(trades) / 100 if trades else float("nan")
        ),
        "exits": dict(Counter(t["exit_reason"] for t in trades)),
        "average_invested": float(pd.Series(invested).mean()),
    }
    return returns, statistics, trades
