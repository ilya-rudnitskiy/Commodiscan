CONFIDENCE_THRESHOLD = 0.60

DIRECTIONAL_SENTIMENTS = ("bullish", "bearish")


def _is_unanimous(all_current_sentiments):
    return (
        len(all_current_sentiments) == 4
        and len(set(all_current_sentiments)) == 1
        and all_current_sentiments[0] in DIRECTIONAL_SENTIMENTS
    )


def rescale_confidence(raw_confidence, sentiment, all_current_sentiments):
    if raw_confidence > 0.80:
        rescaled = 0.80 + (raw_confidence - 0.80) * 0.4
    else:
        rescaled = raw_confidence

    if _is_unanimous(all_current_sentiments):
        rescaled *= 0.85

    return round(float(rescaled), 3)


def meets_threshold(rescaled_confidence):
    return rescaled_confidence > CONFIDENCE_THRESHOLD
