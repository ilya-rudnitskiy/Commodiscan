"""Summary of closed and open trades. Run: python signals/performance.py

Add --replay to see the trades of the last historical replay instead."""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

import config
import data.database as database
from data.database import get_trades, init_db
from signals.portfolio import STARTING_CAPITAL, get_portfolio_state


def summarise_trades(trades):
    if not trades:
        return {"trades": 0, "wins": 0, "win_rate_pct": None, "total_pnl_usd": 0.0,
                "avg_pnl_pct": None}
    wins = sum(1 for t in trades if t["pnl_usd"] > 0)
    return {
        "trades": len(trades),
        "wins": wins,
        "win_rate_pct": round(wins / len(trades) * 100, 1),
        "total_pnl_usd": round(sum(t["pnl_usd"] for t in trades), 2),
        "avg_pnl_pct": round(sum(t["pnl_pct"] for t in trades) / len(trades), 2),
    }


def main():
    label = config.BROKER_MODE
    if "--replay" in sys.argv:
        database.DB_PATH = database.DB_PATH.with_name("replay.db")
        if not database.DB_PATH.exists():
            raise SystemExit("No replay yet. Run: python -m backtest")
        label = "historical replay"

    init_db()
    trades = get_trades()
    summary = summarise_trades(trades)
    state = get_portfolio_state()

    costs = (
        "before commissions" if label == config.PAPER
        else f"after {config.SIMULATED_COST_PER_SIDE:.2%} costs per side"
    )
    print(f"Mode: {label}  (figures {costs})")
    for t in trades:
        print(
            f"  {t['closed_at'][:10]}  {t['commodity']:<14} {t['quantity']:g} {t['etf_ticker']} "
            f"{t['entry_price']:.2f} -> {t['exit_price']:.2f}  "
            f"{t['pnl_usd']:+.2f} ({t['pnl_pct']:+.2f}%)  {t['exit_reason']}"
        )
    print(f"Closed trades:   {summary['trades']}")
    if trades:
        print(f"Win rate:        {summary['win_rate_pct']}% ({summary['wins']} wins)")
        print(f"Average trade:   {summary['avg_pnl_pct']:+.2f}%")
    print(f"Realised P&L:    ${summary['total_pnl_usd']:+,.2f}")
    print(f"Open positions:  {len(state['positions'])}")
    total_return = (state["total_value"] / STARTING_CAPITAL - 1) * 100
    print(f"Portfolio value: ${state['total_value']:,.2f} ({total_return:+.2f}%)")


if __name__ == "__main__":
    main()
