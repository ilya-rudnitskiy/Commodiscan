import json
import logging
import re

logger = logging.getLogger(__name__)

VALID_SENTIMENTS = {"bullish", "bearish", "neutral"}

MAX_KEY_FACTORS = 3

DEFAULT_RESPONSE = {
    "sentiment": "neutral",
    "confidence": 0.0,
    "reasoning": "Parse error",
    "key_factors": [],
}


def strip_markdown_fences(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def parse_llm_response(raw_response, commodity_name):
    cleaned = strip_markdown_fences(raw_response or "")

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as e:
        logger.warning(
            f"Malformed JSON in LLM response for {commodity_name}: {e}. Raw response: {raw_response!r}"
        )
        return dict(DEFAULT_RESPONSE)

    if not isinstance(data, dict):
        logger.warning(
            f"LLM response for {commodity_name} was not a JSON object: {raw_response!r}"
        )
        return dict(DEFAULT_RESPONSE)

    sentiment = data.get("sentiment")
    confidence = data.get("confidence")
    reasoning = data.get("reasoning")
    key_factors = data.get("key_factors")

    errors = []

    if sentiment not in VALID_SENTIMENTS:
        errors.append(f"invalid sentiment: {sentiment!r}")

    is_number = isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
    if not is_number or not (0.0 <= float(confidence) <= 1.0):
        errors.append(f"invalid confidence: {confidence!r}")

    if not isinstance(reasoning, str) or not reasoning.strip():
        errors.append(f"invalid reasoning: {reasoning!r}")

    # Key factors are only shown to people, never used to trade. A list that is too long,
    # empty or odd is tidied up instead of costing us the sentiment.
    if not isinstance(key_factors, list):
        key_factors = []
    key_factors = [f.strip() for f in key_factors if isinstance(f, str) and f.strip()]

    if errors:
        logger.warning(
            f"LLM response for {commodity_name} failed schema validation ({'; '.join(errors)}). "
            f"Raw response: {raw_response!r}"
        )
        return dict(DEFAULT_RESPONSE)

    return {
        "sentiment": sentiment,
        "confidence": float(confidence),
        "reasoning": reasoning.strip(),
        "key_factors": key_factors[:MAX_KEY_FACTORS],
    }
