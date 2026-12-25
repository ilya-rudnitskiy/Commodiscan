import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

import config
from data.database import get_latest_sentiment, init_db, insert_signal
from scrapers.price_fetcher import TICKERS
from signals.calibration import CONFIDENCE_THRESHOLD, meets_threshold, rescale_confidence
from signals.cooldown import is_on_cooldown
from signals.portfolio import get_portfolio_state
from signals.sizer import calculate_position_size

logger = logging.getLogger(__name__)

ETF_PROXIES = {
    "WTI Crude Oil": "USO",
    "Natural Gas": "UNG",
    "Gold": "GLD",
    "Copper": "COPX",
}


def _is_fresh(sentiment_result):
    analysed_at = datetime.fromisoformat(sentiment_result["analysed_at"])
    max_age = timedelta(hours=config.MAX_SENTIMENT_AGE_HOURS)
    return datetime.now(timezone.utc) - analysed_at <= max_age


def generate_signals():
    init_db()

    commodities = list(TICKERS.values())

    sentiment_by_commodity = {
        commodity: get_latest_sentiment(commodity) for commodity in commodities
    }
    for commodity, result in sentiment_by_commodity.items():
        if result is not None and not _is_fresh(result):
            logger.info(
                f"{commodity}: ignoring sentiment from {result['analysed_at']} "
                f"(older than {config.MAX_SENTIMENT_AGE_HOURS}h)"
            )
            sentiment_by_commodity[commodity] = None

    all_current_sentiments = [
        result["sentiment"]
        for result in sentiment_by_commodity.values()
        if result is not None
    ]

    valid_signals = []

    for commodity in commodities:
        sentiment_result = sentiment_by_commodity[commodity]

        if sentiment_result is None:
            logger.info(f"{commodity}: skipped — no current sentiment result")
            continue

        sentiment = sentiment_result["sentiment"]
        if sentiment != "bullish":
            # Long-only: a bearish view means staying out, not selling short.
            logger.info(f"{commodity}: skipped — sentiment is {sentiment} (long-only)")
            continue

        raw_confidence = sentiment_result["confidence"]
        rescaled_confidence = rescale_confidence(
            raw_confidence, sentiment, all_current_sentiments
        )

        if not meets_threshold(rescaled_confidence):
            logger.info(
                f"{commodity}: skipped — rescaled confidence {rescaled_confidence} "
                f"does not exceed the {CONFIDENCE_THRESHOLD} threshold"
            )
            continue

        on_cooldown, cooldown_reason = is_on_cooldown(commodity)
        if on_cooldown:
            logger.info(f"{commodity}: skipped — {cooldown_reason}")
            continue

        portfolio_state = get_portfolio_state()
        if any(p["commodity"] == commodity for p in portfolio_state["positions"]):
            logger.info(f"{commodity}: skipped — a position is already open")
            continue

        sizing_result = calculate_position_size(
            rescaled_confidence, sentiment, portfolio_state, commodity
        )
        if isinstance(sizing_result, tuple):
            _, reason = sizing_result
            logger.info(f"{commodity}: skipped — {reason}")
            continue

        signal = {
            "commodity": commodity,
            "etf_ticker": ETF_PROXIES[commodity],
            "action": "BUY",
            "recommended_allocation_usd": sizing_result["recommended_allocation_usd"],
            "recommended_allocation_pct": sizing_result["recommended_allocation_pct"],
            "raw_confidence": raw_confidence,
            "rescaled_confidence": rescaled_confidence,
            "reasoning": sentiment_result["reasoning"],
            "key_factors": sentiment_result["key_factors"],
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

        insert_signal(signal)
        valid_signals.append(signal)
        logger.info(
            f"{commodity}: signal generated — {signal['action']} "
            f"${signal['recommended_allocation_usd']:.2f} (confidence {rescaled_confidence})"
        )

    return valid_signals


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    for signal in generate_signals():
        print(signal)
