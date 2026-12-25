import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

from data.database import (
    get_cash_balance,
    get_open_positions,
    get_position,
    init_db,
    insert_position,
    record_exit,
    set_cash_balance,
    update_position_current_price,
)

logger = logging.getLogger(__name__)

STARTING_CAPITAL = 10000.0


def _position_value(position):
    return position["current_price"] * position["quantity"]


def _pnl_pct(position):
    if position["entry_price"] == 0:
        return 0.0
    return ((position["current_price"] - position["entry_price"]) / position["entry_price"]) * 100


def _enrich_position(position):
    return {
        "commodity": position["commodity"],
        "etf_ticker": position["etf_ticker"],
        "entry_price": position["entry_price"],
        "current_price": position["current_price"],
        "quantity": position["quantity"],
        "position_value_usd": _position_value(position),
        "pnl_pct": _pnl_pct(position),
        "opened_at": position["opened_at"],
    }


def get_portfolio_state():
    init_db()

    cash = get_cash_balance(STARTING_CAPITAL)
    positions = [_enrich_position(p) for p in get_open_positions()]

    total_position_value = sum(p["position_value_usd"] for p in positions)
    total_value = cash + total_position_value
    deployment_pct = (total_position_value / total_value * 100) if total_value > 0 else 0.0

    return {
        "cash": cash,
        "positions": positions,
        "total_value": total_value,
        "deployment_pct": deployment_pct,
    }


def update_cash(amount):
    init_db()
    new_balance = get_cash_balance(STARTING_CAPITAL) + amount
    set_cash_balance(new_balance)
    return new_balance


def open_position(commodity, etf_ticker, entry_price, quantity, cost):
    init_db()

    if get_position(commodity) is not None:
        raise ValueError(
            f"A position for {commodity} is already open; close it before opening a new one."
        )

    opened_at = datetime.now(timezone.utc).isoformat()
    insert_position(
        commodity=commodity,
        etf_ticker=etf_ticker,
        entry_price=entry_price,
        current_price=entry_price,
        quantity=quantity,
        opened_at=opened_at,
    )
    update_cash(-cost)
    logger.info(
        f"Opened position: {commodity} ({etf_ticker}) x{quantity} @ {entry_price}, cost ${cost:.2f}"
    )


def close_position(commodity, exit_price, reason, quantity=None):
    """Close all of a position, or the part of it that filled. Returns the proceeds."""
    init_db()

    position = get_position(commodity)
    if position is None:
        logger.warning(f"No open position for {commodity} to close")
        return None

    quantity = position["quantity"] if quantity is None else quantity
    if not 0 < quantity <= position["quantity"]:
        raise ValueError(
            f"Cannot close {quantity} shares of {commodity}: {position['quantity']} held"
        )

    get_cash_balance(STARTING_CAPITAL)
    record_exit(
        position, quantity, exit_price, reason, datetime.now(timezone.utc).isoformat()
    )
    proceeds = exit_price * quantity
    logger.info(f"Closed {quantity:g} shares: {commodity} for ${proceeds:.2f} ({reason})")
    return proceeds


def update_position_price(commodity, current_price):
    init_db()

    position = get_position(commodity)
    if position is None:
        logger.warning(f"No open position for {commodity} to update")
        return None

    update_position_current_price(commodity, current_price)
    return _enrich_position(get_position(commodity))


if __name__ == "__main__":
    import json

    print(json.dumps(get_portfolio_state(), indent=2))
