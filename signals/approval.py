import logging
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

from broker.ibkr_bridge import IBKRBridge
from signals import cooldown, portfolio
from signals.sizer import calculate_position_size

logger = logging.getLogger(__name__)

VALID_DECISIONS = {"a", "r", "s"}


def _format_currency(amount):
    return f"${amount:,.2f}"


def _print_portfolio_summary(portfolio_state):
    print("Current portfolio:")
    print(f"  Cash:        {_format_currency(portfolio_state['cash'])}")
    print(f"  Total value: {_format_currency(portfolio_state['total_value'])}")
    print(f"  Deployment:  {portfolio_state['deployment_pct']:.1f}%")
    if portfolio_state["positions"]:
        print("  Open positions:")
        for p in portfolio_state["positions"]:
            print(
                f"    - {p['commodity']} ({p['etf_ticker']}): "
                f"{p['quantity']} shares, {_format_currency(p['position_value_usd'])}, "
                f"PnL {p['pnl_pct']:.1f}%"
            )
    else:
        print("  Open positions: (none)")


def _print_signal(index, total, signal, portfolio_state):
    print()
    print("=" * 64)
    print(f"SIGNAL {index}/{total}: {signal['commodity']} ({signal['etf_ticker']})")
    print("=" * 64)
    print(f"Action:              {signal['action']}")
    print(
        f"Recommended alloc:   {_format_currency(signal['recommended_allocation_usd'])} "
        f"({signal['recommended_allocation_pct']:.1f}% of portfolio)"
    )
    print(f"Raw confidence:      {signal['raw_confidence']}")
    print(f"Rescaled confidence: {signal['rescaled_confidence']}")
    print(f"Reasoning:           {signal['reasoning']}")
    print("Key factors:")
    for factor in signal["key_factors"]:
        print(f"  - {factor}")
    print()
    _print_portfolio_summary(portfolio_state)
    print()


def _prompt_decision():
    while True:
        choice = (
            input("Approve this trade? [a]pprove / [r]eject / [s]kip all remaining: ")
            .strip()
            .lower()
        )
        if choice in VALID_DECISIONS:
            return choice
        print("Please enter 'a', 'r', or 's'.")


def _execute_approved_trade(signal, bridge):
    if signal["action"] != "BUY":
        raise ValueError(f"Entries are long-only, got action {signal['action']!r}")

    # Signals in a batch are sized together, before any of them has traded, so check
    # the limits again against the portfolio as it is now.
    sizing = calculate_position_size(
        signal["rescaled_confidence"],
        "bullish",
        portfolio.get_portfolio_state(),
        signal["commodity"],
    )
    if isinstance(sizing, tuple):
        print(f"  SKIPPED: {sizing[1]}")
        return None
    allocation = min(
        signal["recommended_allocation_usd"], sizing["recommended_allocation_usd"]
    )

    if not bridge.connect():
        print("  FAILED: could not connect to broker; trade not executed.")
        return None

    # The broker must agree that nothing is held or pending, or an earlier order whose
    # outcome was never confirmed could be bought twice.
    if not bridge.matches_expected_position(signal["etf_ticker"], 0):
        print(f"  FAILED: broker state for {signal['etf_ticker']} does not match; not trading.")
        bridge.disconnect()
        return None

    price = bridge.get_etf_price(signal["etf_ticker"])
    if price is None:
        print(
            f"  FAILED: could not fetch current price for {signal['etf_ticker']}; "
            f"trade not executed."
        )
        bridge.disconnect()
        return None

    quantity = bridge.calculate_quantity(allocation, price)
    if quantity <= 0:
        print(
            f"  FAILED: allocation of {_format_currency(allocation)} "
            f"at ${price:.2f}/share rounds down to 0 shares; trade not executed."
        )
        bridge.disconnect()
        return None

    order_result = bridge.place_market_order(signal["etf_ticker"], signal["action"], quantity)
    bridge.disconnect()

    if order_result is None:
        print(f"  FAILED: order placement failed for {signal['etf_ticker']}.")
        return None

    fill_price = order_result["fill_price"]
    quantity = order_result["quantity"]
    cost = fill_price * quantity

    print(
        f"  FILLED: {signal['action']} {quantity} {signal['etf_ticker']} @ ${fill_price:.2f} "
        f"(order id: {order_result['order_id']}, total {_format_currency(cost)})"
    )

    portfolio.open_position(
        commodity=signal["commodity"],
        etf_ticker=signal["etf_ticker"],
        entry_price=fill_price,
        quantity=quantity,
        cost=cost,
    )
    cooldown.record_trade_completion(signal["commodity"])

    return cost


def present_and_approve_signals(signals, auto_approve=False):
    approved_count = 0
    rejected_count = 0
    total_allocated = 0.0

    total = len(signals)
    bridge = IBKRBridge()

    for index, signal in enumerate(signals, start=1):
        portfolio_state = portfolio.get_portfolio_state()
        _print_signal(index, total, signal, portfolio_state)

        if auto_approve:
            print("Auto-approved.")
            decision = "a"
        else:
            decision = _prompt_decision()

        if decision == "s":
            remaining = total - index + 1
            print(f"Skipping all {remaining} remaining signal(s).")
            break

        if decision == "r":
            reason = input("Reason for rejection (optional): ").strip()
            logger.info(
                f"{signal['commodity']}: signal rejected"
                + (f" — {reason}" if reason else "")
            )
            rejected_count += 1
            continue

        cost = _execute_approved_trade(signal, bridge)
        if cost is None:
            logger.warning(f"{signal['commodity']}: approved but execution failed")
            continue

        logger.info(f"{signal['commodity']}: trade executed and recorded")
        approved_count += 1
        total_allocated += cost

    return {
        "approved_count": approved_count,
        "rejected_count": rejected_count,
        "total_allocated": round(total_allocated, 2),
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    from signals.signal_generator import generate_signals

    pending_signals = generate_signals()
    if not pending_signals:
        print("No valid signals to review.")
    else:
        summary = present_and_approve_signals(pending_signals)
        print()
        print("Summary:", summary)
