import asyncio
import logging
import math
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

import yfinance as yf

import config

# ib_insync's eventkit dependency requires a current event loop at import time;
# newer Python no longer creates one implicitly outside the main thread's first use.
try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from ib_insync import IB, MarketOrder, Stock

logger = logging.getLogger(__name__)

IBKR_HOST = "127.0.0.1"
IBKR_PORT = 7497
IBKR_CLIENT_ID = 1
ORDER_FILL_TIMEOUT_SECONDS = 30
ORDER_CANCEL_TIMEOUT_SECONDS = 10
PRICE_TIMEOUT_SECONDS = 10
DELAYED_MARKET_DATA = 3  # live quotes where subscribed, otherwise 15-minute delayed


def _ensure_event_loop():
    """ib_insync needs an event loop, and scheduler jobs run in threads without one."""
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())


def latest_market_price(ticker):
    """The price that simulated trades use."""
    try:
        price = yf.Ticker(ticker).fast_info.get("lastPrice")
    except Exception as e:
        logger.error(f"Error fetching simulated price for {ticker} from yfinance: {e}")
        return None

    if price is None:
        logger.error(f"No price data returned for {ticker} (simulation mode)")
    return price


class IBKRBridge:
    def __init__(self, simulation_mode=None):
        if simulation_mode is None:
            simulation_mode = config.BROKER_MODE == config.SIMULATION
        self.simulation_mode = simulation_mode
        self.ib = None
        self._connected = False
        self._simulated_order_count = 0

    def connect(self):
        if self.simulation_mode:
            logger.info("Simulation mode enabled — skipping TWS connection.")
            self._connected = True
            return True

        _ensure_event_loop()
        self.ib = IB()
        try:
            self.ib.connect(IBKR_HOST, IBKR_PORT, clientId=IBKR_CLIENT_ID, timeout=10)
        except Exception as e:
            logger.error(
                f"Could not connect to TWS at {IBKR_HOST}:{IBKR_PORT}. "
                f"Make sure TWS (or IB Gateway) is running with the API enabled for "
                f"paper trading on port {IBKR_PORT}. Error: {e}"
            )
            self._connected = False
            return False

        self._connected = self.ib.isConnected()
        if not self._connected:
            logger.error(f"Could not connect to TWS at {IBKR_HOST}:{IBKR_PORT}.")
            return False

        # IBKR paper account numbers start with D. Refuse anything else, whatever the port.
        accounts = self.ib.managedAccounts()
        if not accounts or not all(a.startswith("D") for a in accounts):
            logger.error("TWS is not logged in to a paper account; refusing to trade.")
            self.disconnect()
            return False
        return True

    def disconnect(self):
        if self.simulation_mode:
            self._connected = False
            return

        if self.ib is not None and self.ib.isConnected():
            self.ib.disconnect()
        self._connected = False

    def get_etf_price(self, ticker):
        if self.simulation_mode:
            return latest_market_price(ticker)

        if not self._connected:
            logger.error("Not connected to TWS. Call connect() first.")
            return None

        try:
            contract = Stock(ticker, "SMART", "USD")
            self.ib.qualifyContracts(contract)
            self.ib.reqMarketDataType(DELAYED_MARKET_DATA)
            market_data = self.ib.reqMktData(contract, "", False, False)
            price = math.nan
            for _ in range(PRICE_TIMEOUT_SECONDS):
                self.ib.sleep(1)
                price = market_data.marketPrice()
                if price > 0:
                    break
            self.ib.cancelMktData(contract)

            if not price > 0:
                logger.error(
                    f"No market price available for {ticker} — the market may be closed "
                    f"or the contract could not be resolved."
                )
                return None
            return price
        except Exception as e:
            logger.error(f"Error fetching price for {ticker} from TWS: {e}")
            return None

    def calculate_quantity(self, allocation_usd, etf_price):
        if etf_price is None or etf_price <= 0:
            logger.error(f"Invalid ETF price for quantity calculation: {etf_price}")
            return 0
        return math.floor(allocation_usd / etf_price)

    def place_market_order(self, ticker, action, quantity):
        if quantity <= 0:
            logger.error(
                f"Cannot place order for {ticker}: quantity must be positive (got {quantity})"
            )
            return None

        if self.simulation_mode:
            price = self.get_etf_price(ticker)
            if price is None:
                logger.error(f"Simulated order for {ticker} failed: could not fetch price")
                return None

            cost = config.SIMULATED_COST_PER_SIDE
            price *= 1 + cost if action == "BUY" else 1 - cost
            self._simulated_order_count += 1
            order_id = f"SIM-{self._simulated_order_count}"
            logger.info(
                f"[SIMULATED TRADE] {action} {quantity} {ticker} @ ${price:.2f} "
                f"(order id: {order_id})"
            )
            return {"order_id": order_id, "fill_price": price, "quantity": quantity}

        if not self._connected:
            logger.error("Not connected to TWS. Call connect() first.")
            return None

        try:
            contract = Stock(ticker, "SMART", "USD")
            self.ib.qualifyContracts(contract)
            order = MarketOrder(action, quantity)
            trade = self.ib.placeOrder(contract, order)

            if not self._wait_until_done(trade, ORDER_FILL_TIMEOUT_SECONDS):
                logger.warning(
                    f"Order for {ticker} not filled after {ORDER_FILL_TIMEOUT_SECONDS}s "
                    f"(status: {trade.orderStatus.status}); cancelling it."
                )
                if self.ib.isConnected():
                    self.ib.cancelOrder(order)
                if not self._wait_until_done(trade, ORDER_CANCEL_TIMEOUT_SECONDS):
                    logger.error(
                        f"Could not confirm what happened to the order for {ticker} (status: "
                        f"{trade.orderStatus.status}). Check TWS. {ticker} will not be traded "
                        f"while the broker's position differs from the local record."
                    )

            # Shares can fill before (or while) an order is cancelled, so go by what
            # filled, not by the final status.
            filled = trade.orderStatus.filled
            if not filled > 0:
                logger.error(
                    f"Order for {ticker} did not fill (status: {trade.orderStatus.status}). "
                    f"This can happen outside market hours or if the order was rejected."
                )
                return None

            fill_price = trade.orderStatus.avgFillPrice
            order_id = trade.order.orderId
            logger.info(
                f"Order filled: {action} {filled:g} of {quantity:g} {ticker} "
                f"@ ${fill_price:.2f} (order id: {order_id})"
            )
            return {"order_id": order_id, "fill_price": fill_price, "quantity": filled}
        except Exception as e:
            logger.error(f"Error placing order for {ticker}: {e}")
            return None

    def _wait_until_done(self, trade, timeout_seconds):
        for _ in range(timeout_seconds):
            if trade.isDone() or not self.ib.isConnected():
                break
            self.ib.sleep(1)
        return trade.isDone()

    def matches_expected_position(self, ticker, expected_quantity):
        """True if the broker holds exactly this many shares and has no order pending."""
        if self.simulation_mode:
            return True

        held = self.get_position(ticker)
        if held is None:
            return False
        try:
            pending = [
                t for t in self.ib.reqAllOpenOrders()
                if t.contract.symbol == ticker and not t.isDone()
            ]
        except Exception as e:
            logger.error(f"Error fetching open orders for {ticker}: {e}")
            return False

        if held != expected_quantity or pending:
            logger.error(
                f"{ticker}: broker holds {held:g} shares with {len(pending)} order(s) pending, "
                f"but the local record says {expected_quantity:g} shares. Fix this in TWS."
            )
            return False
        return True

    def get_position(self, ticker):
        if self.simulation_mode:
            logger.warning(
                f"get_position({ticker}) called in simulation mode — IBKRBridge does not "
                f"track simulated holdings; use signals/portfolio.py for paper position state."
            )
            return 0

        if not self._connected:
            logger.error("Not connected to TWS. Call connect() first.")
            return None

        try:
            for position in self.ib.positions():
                if position.contract.symbol == ticker:
                    return position.position
            return 0
        except Exception as e:
            logger.error(f"Error fetching position for {ticker}: {e}")
            return None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    bridge = IBKRBridge(simulation_mode=True)
    bridge.connect()
    price = bridge.get_etf_price("GLD")
    print("GLD price:", price)
    if price:
        quantity = bridge.calculate_quantity(1500, price)
        print("quantity for $1500:", quantity)
        print(bridge.place_market_order("GLD", "BUY", quantity))
    bridge.disconnect()
