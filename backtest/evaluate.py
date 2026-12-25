"""Turns scores and prices into results. No network, no LLM: same inputs, same answer."""

import numpy as np
import pandas as pd

from backtest import settings
from signals.calibration import meets_threshold, rescale_confidence
from signals.sizer import MAX_ALLOCATION_PCT

DIRECTION = {"bullish": 1, "bearish": -1, "neutral": 0}
CONFIDENCE_BANDS = [(0.0, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 1.0)]


def build_tables(scores, opens, closes, days):
    """Day x commodity tables. NaN in `score` means there was no score that day."""
    columns = list(opens.columns)
    returns = (opens.shift(-1) / opens - 1).loc[days]  # today's open to the next open

    empty = pd.DataFrame(np.nan, index=days, columns=columns)
    score, raw, weight = empty.copy(), empty.copy(), empty.copy()
    for day, group in scores[scores["day"].isin(days)].groupby("day"):
        sentiments = list(group["sentiment"])
        for row in group.itertuples():
            confidence = rescale_confidence(row.confidence, row.sentiment, sentiments)
            score.loc[day, row.commodity] = DIRECTION[row.sentiment] * confidence
            raw.loc[day, row.commodity] = row.confidence
            buys = row.sentiment == "bullish" and meets_threshold(confidence)
            half_kelly = (2 * confidence - 1) / 2
            weight.loc[day, row.commodity] = min(half_kelly, MAX_ALLOCATION_PCT) if buys else 0.0

    # Known before today's open: yesterday's close against the close 20 days earlier.
    trend = (closes.shift(1) / closes.shift(1 + settings.MOMENTUM_DAYS) - 1).loc[days]
    momentum = (trend > 0) * MAX_ALLOCATION_PCT
    hold = pd.DataFrame(MAX_ALLOCATION_PCT, index=days, columns=columns)
    return {"returns": returns, "score": score, "raw_confidence": raw,
            "weights": {"CommodiScan": weight, "Buy and hold": hold, "Momentum": momentum}}


# --- does the score predict the next day? ---

def information_coefficient(score, returns):
    """Correlation of score and return, each standardised within its own commodity first,
    so that one commodity simply rising all year does not count as skill."""
    valid = ~np.isnan(score) & ~np.isnan(returns)
    xs, ys = [], []
    for j in range(score.shape[1]):
        x, y = score[valid[:, j], j], returns[valid[:, j], j]
        if len(x) > 2 and x.std() > 1e-12 and y.std() > 1e-12:
            xs.append((x - x.mean()) / x.std())
            ys.append((y - y.mean()) / y.std())
    if not xs:
        return np.nan
    return float(np.mean(np.concatenate(xs) * np.concatenate(ys)))


def shift_test(score, returns):
    """One-sided p-value: how often do the same scores do as well on the wrong dates?

    All commodities shift together, which keeps the scores' own patterns and the links
    between commodities intact. Ordinary p-values ignore both and look too good.
    """
    observed = information_coefficient(score, returns)
    gap = settings.MIN_SHIFT_DAYS
    shifted = np.array([
        information_coefficient(np.roll(score, k, axis=0), returns)
        for k in range(gap, len(score) - gap + 1)
    ])
    shifted = shifted[~np.isnan(shifted)]
    if np.isnan(observed) or not len(shifted):
        return observed, np.nan
    return observed, float((1 + (shifted >= observed - 1e-12).sum()) / (1 + len(shifted)))


def hit_rate(score, returns):
    """Share of bullish and bearish calls where the price moved that way."""
    called = ~np.isnan(score) & (score != 0) & ~np.isnan(returns) & (returns != 0)
    n = int(called.sum())
    hits = int((np.sign(score[called]) == np.sign(returns[called])).sum())
    return (hits / n if n else np.nan), n


def bootstrap_interval(statistic, score, returns):
    """95% interval from resampling whole weeks, with all commodities kept together."""
    rng = np.random.default_rng(0)
    days, block = len(score), settings.BOOTSTRAP_BLOCK_DAYS
    values = []
    for _ in range(settings.BOOTSTRAP_SAMPLES):
        starts = rng.integers(0, days, size=int(np.ceil(days / block)))
        rows = (starts[:, None] + np.arange(block)).ravel()[:days] % days
        values.append(statistic(score[rows], returns[rows]))
    values = np.array(values, dtype=float)
    if np.isnan(values).all():
        return [np.nan, np.nan]
    return [float(v) for v in np.nanpercentile(values, [2.5, 97.5])]


def calibration(score, raw_confidence, returns):
    """Half-Kelly treats confidence as the chance of being right. Is it?"""
    rows = []
    for low, high in CONFIDENCE_BANDS:
        top = raw_confidence <= high if high == 1.0 else raw_confidence < high
        band = np.where((raw_confidence >= low) & top, score, np.nan)
        rate, n = hit_rate(band, returns)
        called = ~np.isnan(band) & (band != 0) & ~np.isnan(returns) & (returns != 0)
        rows.append({
            "band": f"{low:.1f}-{high:.1f}", "calls": n, "hit_rate": rate,
            "mean_confidence": float(raw_confidence[called].mean()) if n else np.nan,
        })
    return rows


# --- would trading on it have made money? ---

def simulate(weights, returns, traded, cost_per_side):
    """Daily portfolio returns after costs. All strategies trade only on days with a score,
    so a gap in the news data affects them equally and is not charged as a trade."""
    w = np.where(traded, np.nan_to_num(weights), 0.0)
    r = np.nan_to_num(returns)
    costs, trades = np.zeros(len(w)), 0
    for j in range(w.shape[1]):
        rows = np.flatnonzero(traded[:, j])
        if not len(rows):
            continue
        held = w[rows, j]
        changes = np.abs(np.diff(held, prepend=0.0))
        costs[rows] += changes * cost_per_side
        costs[rows[-1]] += held[-1] * cost_per_side  # sell what is left at the end
        trades += int(((held > 0) & (np.concatenate([[0.0], held[:-1]]) == 0)).sum())
    return (w * r).sum(axis=1) - costs, w, trades


def performance(daily, weights, trades):
    equity = np.cumprod(1 + daily)
    peak = np.maximum.accumulate(np.concatenate([[1.0], equity]))[1:]
    spread = daily.std(ddof=1) if len(daily) > 1 else 0.0
    return {
        "total_return": float(equity[-1] - 1),
        "volatility": float(spread * np.sqrt(252)),
        "sharpe": float(daily.mean() / spread * np.sqrt(252)) if spread > 1e-12 else np.nan,
        "max_drawdown": float((equity / peak - 1).min()),
        "average_invested": float(weights.sum(axis=1).mean()),
        "trades": trades,
    }


def verdict(result):
    if result["days"] < settings.MIN_DAYS or result["scores"] < settings.MIN_SCORES:
        return "There is too little data to draw a conclusion."
    predicts = result["ic"] > 0 and result["p_value"] < settings.SIGNIFICANCE
    sharpe = {name: s["sharpe"] for name, s in result["strategies"].items()}
    beats = all(sharpe["CommodiScan"] > s for n, s in sharpe.items() if n != "CommodiScan")
    if predicts and beats:
        return ("The scores predicted next-day moves better than chance, and the strategy beat both "
                "simple alternatives for its risk, after costs.")
    if predicts:
        return ("The scores predicted next-day moves better than chance, but the strategy did not "
                "beat both simple alternatives for its risk, after costs.")
    return "There is no reliable evidence that the scores predict next-day moves."


def evaluate(scores, opens, closes, days):
    """Returns (summary, daily returns by strategy)."""
    scored_days = sorted(set(scores["day"]) & set(days))
    if not scored_days:
        raise SystemExit("Nothing has been scored yet, so there is nothing to report.")
    days = [d for d in days if scored_days[0] <= d <= scored_days[-1]]
    tables = build_tables(scores, opens, closes, days)
    score, returns = tables["score"].to_numpy(), tables["returns"].to_numpy()
    traded = ~np.isnan(score)

    ic, p_value = shift_test(score, returns)
    rate, calls = hit_rate(score, returns)
    called = traded & (score != 0)
    result = {
        "first_day": days[0], "last_day": days[-1],
        "days": len(scored_days), "scores": int(traded.sum()),
        "ic": ic, "p_value": p_value,
        "ic_interval": bootstrap_interval(information_coefficient, score, returns),
        "hit_rate": rate, "calls": calls,
        "hit_rate_interval": bootstrap_interval(lambda s, r: hit_rate(s, r)[0], score, returns),
        # What always saying "up" would have scored on the same calls.
        "always_up_hit_rate": hit_rate(np.where(called, 1.0, np.nan), returns)[0],
        "sentiment_counts": {
            name: int((np.sign(score[traded]) == sign).sum()) for name, sign in DIRECTION.items()
        },
        "by_commodity": {
            name: {
                "scores": int(traded[:, j].sum()),
                "ic": information_coefficient(score[:, [j]], returns[:, [j]]),
                "hit_rate": hit_rate(score[:, [j]], returns[:, [j]])[0],
            }
            for j, name in enumerate(tables["score"].columns)
        },
        "calibration": calibration(score, tables["raw_confidence"].to_numpy(), returns),
        "strategies": {}, "sharpe_by_cost_bps": {},
    }

    daily = pd.DataFrame(index=days)
    for name, weights in tables["weights"].items():
        values, held, trades = simulate(weights.to_numpy(), returns, traded, settings.COST_PER_SIDE)
        daily[name] = values
        result["strategies"][name] = performance(values, held, trades)
        result["sharpe_by_cost_bps"][name] = {
            bps: performance(*simulate(weights.to_numpy(), returns, traded, bps / 1e4))["sharpe"]
            for bps in (0, 5, 10, 20)
        }
    result["verdict"] = verdict(result)
    return result, daily
