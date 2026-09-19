import logging
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

sys.path.append(str(Path(__file__).resolve().parent.parent))

from broker.ibkr_bridge import IBKRBridge
from llm.analyser import analyse_commodity
from scrapers.news_scraper import main as run_news_scraper
from scrapers.price_fetcher import TICKERS
from scrapers.price_fetcher import main as run_price_fetcher
from signals.approval import present_and_approve_signals
from signals.portfolio import get_portfolio_state
from signals.position_monitor import check_exit_conditions
from signals.signal_generator import generate_signals

EASTERN = ZoneInfo("America/New_York")
WINDOW_START = (9, 15)
WINDOW_END = (16, 30)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("commodiscan.scheduler")


def within_trading_window():
    now = datetime.now(EASTERN)
    if now.weekday() > 4:
        return False
    start = now.replace(
        hour=WINDOW_START[0], minute=WINDOW_START[1], second=0, microsecond=0
    )
    end = now.replace(
        hour=WINDOW_END[0], minute=WINDOW_END[1], second=0, microsecond=0
    )
    return start <= now <= end


def run_job(name, func, enforce_window=True):
    if enforce_window and not within_trading_window():
        logger.info(f"{name}: outside trading window, skipping")
        return

    logger.info(f"{name}: starting")
    try:
        func()
        logger.info(f"{name}: succeeded")
    except (Exception, SystemExit) as e:
        logger.error(f"{name}: failed - {e}")


def run_news_job():
    run_job("News scraper", run_news_scraper)


def run_price_job():
    run_job("Price fetcher", run_price_fetcher)


def analyse_all_commodities():
    for ticker, commodity in TICKERS.items():
        result = analyse_commodity(commodity, ticker)
        if result is None:
            logger.warning(f"{commodity} ({ticker}): not enough headlines to analyse")
            continue
        logger.info(
            f"{commodity} ({ticker}): {result['sentiment']} "
            f"(confidence: {result['confidence']:.2f})"
        )


def run_sentiment_job():
    run_job("Sentiment analysis", analyse_all_commodities)


def generate_and_approve_signals():
    signals = generate_signals()
    if not signals:
        logger.info("No valid signals generated this cycle.")
        return

    summary = present_and_approve_signals(signals)
    logger.info(
        f"Signal approval summary: {summary['approved_count']} approved, "
        f"{summary['rejected_count']} rejected, "
        f"${summary['total_allocated']:.2f} allocated"
    )


def run_signal_job():
    run_job("Signal generation & approval", generate_and_approve_signals)


def monitor_positions():
    exited = check_exit_conditions()
    if exited:
        details = ", ".join(f"{e['commodity']} ({e['reason']})" for e in exited)
        logger.info(f"Position monitor: {len(exited)} position(s) exited — {details}")
    else:
        logger.info("Position monitor: no exit conditions triggered.")


def run_position_monitor_job():
    run_job("Position monitor", monitor_positions)


def run_startup_checks():
    print("=" * 64)
    print("CommodiScan Scheduler — Startup Checks")
    print("=" * 64)

    bridge = IBKRBridge(simulation_mode=False)
    if bridge.connect():
        print("IBKR TWS connection: OK")
        bridge.disconnect()
    else:
        print(
            "WARNING: Could not connect to IBKR TWS. Live order placement will not be "
            "available until TWS (paper trading, port 7497) is running and reachable."
        )

    print()
    state = get_portfolio_state()
    print("Current portfolio state:")
    print(f"  Cash:        ${state['cash']:,.2f}")
    print(f"  Total value: ${state['total_value']:,.2f}")
    print(f"  Deployment:  {state['deployment_pct']:.1f}%")
    if state["positions"]:
        print("  Open positions:")
        for p in state["positions"]:
            print(
                f"    - {p['commodity']} ({p['etf_ticker']}): "
                f"{p['quantity']} shares, PnL {p['pnl_pct']:.1f}%"
            )
    else:
        print("  Open positions: (none)")
    print("=" * 64)


def main():
    logger.info("Starting CommodiScan scheduler")

    run_startup_checks()

    run_job("News scraper", run_news_scraper, enforce_window=False)
    run_job("Price fetcher", run_price_fetcher, enforce_window=False)

    scheduler = BlockingScheduler(timezone=EASTERN)

    scheduler.add_job(
        run_news_job,
        trigger=CronTrigger(
            day_of_week="mon-fri", hour="9-16", minute="*/30", timezone=EASTERN
        ),
        id="news_scraper",
        name="News scraper (every 30 min, 09:15-16:30 ET Mon-Fri)",
    )

    scheduler.add_job(
        run_price_job,
        trigger=CronTrigger(
            day_of_week="mon-fri", hour="9-16", minute="*/15", timezone=EASTERN
        ),
        id="price_fetcher",
        name="Price fetcher (every 15 min, 09:15-16:30 ET Mon-Fri)",
    )

    scheduler.add_job(
        run_sentiment_job,
        trigger=CronTrigger(
            day_of_week="mon-fri", hour="9-16", minute="2,32", timezone=EASTERN
        ),
        id="sentiment_analysis",
        name="Sentiment analysis (every 30 min, 2 min after news scraper, 09:15-16:30 ET Mon-Fri)",
    )

    scheduler.add_job(
        run_signal_job,
        trigger=CronTrigger(
            day_of_week="mon-fri", hour="9-16", minute="5,35", timezone=EASTERN
        ),
        id="signal_generation",
        name=(
            "Signal generation & approval (every 30 min, 3 min after sentiment "
            "analysis, 09:15-16:30 ET Mon-Fri)"
        ),
    )

    scheduler.add_job(
        run_position_monitor_job,
        trigger=CronTrigger(
            day_of_week="mon-fri", hour="9-16", minute="*/10", timezone=EASTERN
        ),
        id="position_monitor",
        name="Position monitor / stop-loss & take-profit (every 10 min, 09:15-16:30 ET Mon-Fri)",
    )

    logger.info("Scheduler started. Press Ctrl+C to exit.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped")


if __name__ == "__main__":
    main()
