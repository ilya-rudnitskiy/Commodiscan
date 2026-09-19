import logging
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

from broker.ibkr_bridge import IBKRBridge
from signals import cooldown, portfolio

logger = logging.getLogger(__name__)

STOP_LOSS_PCT = -5.0
TAKE_PROFIT_PCT = 8.0


def _check_exit_reason(pnl_pct):
    if pnl_pct < STOP_LOSS_PCT:
        return "stop_loss"
    if pnl_pct > TAKE_PROFIT_PCT:
        return "take_profit"
    return None


def check_exit_conditions():
    positions = portfolio.get_portfolio_state()["positions"]

    if not positions:
        logger.info("No open positions to monitor.")
        return []

    exited = []
    bridge = IBKRBridge(simulation_mode=True)

    if not bridge.connect():
        logger.error("Could not connect to broker; skipping exit-condition check.")
        return exited

    try:
        for position in positions:
            commodity = position["commodity"]
            etf_ticker = position["etf_ticker"]
            quantity = position["quantity"]

            current_price = bridge.get_etf_price(etf_ticker)
            if current_price is None:
                logger.warning(
                    f"{commodity}: could not fetch current price; skipping exit check."
                )
                continue

            updated = portfolio.update_position_price(commodity, current_price)
            if updated is None:
                logger.warning(f"{commodity}: position disappeared during check; skipping.")
                continue

            pnl_pct = updated["pnl_pct"]
            reason = _check_exit_reason(pnl_pct)
            if reason is None:
                continue

            label = "STOP-LOSS" if reason == "stop_loss" else "TAKE-PROFIT"
            print(
                f"\n*** {label} TRIGGERED: {commodity} ({etf_ticker}) PnL {pnl_pct:.2f}% "
                f"— exiting position automatically ***"
            )

            order_result = bridge.place_market_order(etf_ticker, "SELL", quantity)
            if order_result is None:
                logger.error(
                    f"{commodity}: {label} triggered but order placement failed; "
                    f"position remains open — manual attention required."
                )
                continue

            proceeds = portfolio.close_position(commodity)
            cooldown.record_trade_completion(commodity)

            logger.info(
                f"{commodity}: exited via {reason} at PnL {pnl_pct:.2f}% "
                f"(fill ${order_result['fill_price']:.2f}, proceeds ${proceeds:.2f})"
            )

            exited.append(
                {
                    "commodity": commodity,
                    "etf_ticker": etf_ticker,
                    "reason": reason,
                    "pnl_pct": pnl_pct,
                    "exit_price": order_result["fill_price"],
                    "quantity": quantity,
                    "proceeds": proceeds,
                }
            )
    finally:
        bridge.disconnect()

    return exited


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    result = check_exit_conditions()
    print()
    print("Positions exited:", result)
