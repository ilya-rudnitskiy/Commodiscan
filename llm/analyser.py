import logging
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

import config
from data.database import get_last_headlines, init_db, insert_sentiment_result
from llm.ollama_client import query_ollama
from llm.prompt_builder import build_commodity_prompt
from llm.response_parser import parse_llm_response

logger = logging.getLogger(__name__)

MIN_HEADLINES = 5
HEADLINE_LIMIT = 25


def analyse_commodity(commodity_name, ticker):
    init_db()

    headlines = get_last_headlines(
        commodity_name, n=HEADLINE_LIMIT, max_age_hours=config.MAX_HEADLINE_AGE_HOURS
    )
    if len(headlines) < MIN_HEADLINES:
        logger.warning(
            f"Not enough recent headlines to analyse {commodity_name}: "
            f"found {len(headlines)}, need at least {MIN_HEADLINES}"
        )
        return None

    system_prompt, user_prompt = build_commodity_prompt(commodity_name, headlines)
    raw_response = query_ollama(user_prompt, system_prompt)
    parsed = parse_llm_response(raw_response, commodity_name)

    insert_sentiment_result(commodity_name, ticker, parsed, len(headlines))

    return parsed


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    result = analyse_commodity("Gold", "GC=F")
    print(result)
