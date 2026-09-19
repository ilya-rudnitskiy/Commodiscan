import asyncio
import logging
import math
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

import yfinance as yf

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


class IBKRBridge:
    def __init__(self, simulation_mode=True):
        self.simulation_mode = simulation_mode
        self.ib = None
        self._connected = False
        self._simulated_order_count = 0

    def connect(self):
        if self.simulation_mode:
            logger.info("Simulation mode enabled — skipping TWS connection.")
            self._connected = True
            return True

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
        return self._connected

    def disconnect(self):
        if self.simulation_mode:
            self._connected = False
            return

        if self.ib is not None and self.ib.isConnected():
            self.ib.disconnect()
        self._connected = False

    def get_etf_price(self, ticker):
        if self.simulation_mode:
            try:
                fast_info = yf.Ticker(ticker).fast_info
                price = fast_info.get("lastPrice")
            except Exception as e:
                logger.error(f"Error fetching simulated price for {ticker} from yfinance: {e}")
                return None

            if price is None:
                logger.error(f"No price data returned for {ticker} (simulation mode)")
                return None
            return price

        if not self._connected:
            logger.error("Not connected to TWS. Call connect() first.")
            return None

        try:
            contract = Stock(ticker, "SMART", "USD")
            self.ib.qualifyContracts(contract)
            market_data = self.ib.reqMktData(contract, "", False, False)
            self.ib.sleep(2)
            price = market_data.marketPrice()
            self.ib.cancelMktData(contract)

            if price is None or price != price:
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

            self._simulated_order_count += 1
            order_id = f"SIM-{self._simulated_order_count}"
            logger.info(
                f"[SIMULATED TRADE] {action} {quantity} {ticker} @ ${price:.2f} "
                f"(order id: {order_id})"
            )
            return {"order_id": order_id, "fill_price": price}

        if not self._connected:
            logger.error("Not connected to TWS. Call connect() first.")
            return None

        try:
            contract = Stock(ticker, "SMART", "USD")
            self.ib.qualifyContracts(contract)
            order = MarketOrder(action, quantity)
            trade = self.ib.placeOrder(contract, order)

            for _ in range(ORDER_FILL_TIMEOUT_SECONDS):
                if trade.isDone():
                    break
                if not self.ib.isConnected():
                    logger.error(
                        f"Lost connection to TWS while the order for {ticker} was pending. "
                        f"Order status is unknown — check TWS directly before retrying."
                    )
                    return None
                self.ib.sleep(1)

            if trade.orderStatus.status != "Filled":
                logger.error(
                    f"Order for {ticker} did not fill (status: {trade.orderStatus.status}). "
                    f"This can happen outside market hours or if the order was rejected."
                )
                return None

            fill_price = trade.orderStatus.avgFillPrice
            order_id = trade.order.orderId
            logger.info(
                f"Order filled: {action} {quantity} {ticker} @ ${fill_price:.2f} "
                f"(order id: {order_id})"
            )
            return {"order_id": order_id, "fill_price": fill_price}
        except Exception as e:
            logger.error(f"Error placing order for {ticker}: {e}")
            return None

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
