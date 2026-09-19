import json
import logging
import re

logger = logging.getLogger(__name__)

VALID_SENTIMENTS = {"bullish", "bearish", "neutral"}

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

    if (
        not isinstance(key_factors, list)
        or not (1 <= len(key_factors) <= 3)
        or not all(isinstance(f, str) and f.strip() for f in key_factors)
    ):
        errors.append(f"invalid key_factors: {key_factors!r}")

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
        "key_factors": [f.strip() for f in key_factors],
    }
