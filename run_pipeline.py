import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))

from scheduler.main import (
    analyse_all_commodities,
    logger,
    run_job,
    run_news_scraper,
    run_price_fetcher,
)
from signals.approval import present_and_approve_signals
from signals.position_monitor import check_exit_conditions
from signals.signal_generator import generate_signals


def run_position_monitor():
    exited = check_exit_conditions()
    if exited:
        details = ", ".join(f"{e['commodity']} ({e['reason']})" for e in exited)
        logger.info(f"{len(exited)} position(s) exited — {details}")
    else:
        logger.info("No exit conditions triggered.")


def run_generate_and_review_signals():
    signals = generate_signals()
    if not signals:
        logger.info("No valid signals generated this run.")
        return

    summary = present_and_approve_signals(signals)
    logger.info(
        f"Signal review complete: {summary['approved_count']} approved, "
        f"{summary['rejected_count']} rejected, "
        f"${summary['total_allocated']:.2f} allocated"
    )


def run_pipeline():
    print("=" * 64)
    print("CommodiScan — Full Pipeline Run")
    print("=" * 64)

    run_job("News scraper", run_news_scraper, enforce_window=False)
    run_job("Price fetcher", run_price_fetcher, enforce_window=False)
    run_job("Sentiment analysis", analyse_all_commodities, enforce_window=False)
    run_job("Position monitor", run_position_monitor, enforce_window=False)
    run_job(
        "Signal generation & review", run_generate_and_review_signals, enforce_window=False
    )


if __name__ == "__main__":
    run_pipeline()
