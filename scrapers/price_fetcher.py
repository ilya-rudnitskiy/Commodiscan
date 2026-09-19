import sys
from datetime import datetime, timezone
from pathlib import Path

import yfinance as yf

sys.path.append(str(Path(__file__).resolve().parent.parent))

from data.database import init_db, insert_price

TICKERS = {
    "CL=F": "WTI Crude Oil",
    "NG=F": "Natural Gas",
    "GC=F": "Gold",
    "HG=F": "Copper",
}


def fetch_price(ticker):
    try:
        fast_info = yf.Ticker(ticker).fast_info
        price = fast_info.get("lastPrice")
    except Exception as e:
        print(f"Error fetching {ticker} from yfinance: {e}")
        return None

    if price is None:
        print(f"No price data returned for {ticker}")
        return None

    return price


def main():
    init_db()

    success_count = 0
    failure_count = 0
    timestamp = datetime.now(timezone.utc).isoformat()

    for ticker, commodity in TICKERS.items():
        price = fetch_price(ticker)
        if price is None:
            failure_count += 1
            continue

        insert_price(
            commodity=commodity, ticker=ticker, price=price, timestamp=timestamp
        )
        print(f"{commodity} ({ticker}): {price}")
        success_count += 1

    print(f"\n{success_count} prices stored, {failure_count} failed")


if __name__ == "__main__":
    main()
