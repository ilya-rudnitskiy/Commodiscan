MAX_ALLOCATION_PCT = 0.15
MIN_CASH_RESERVE_PCT = 0.40
MAX_TOTAL_DEPLOYMENT_PCT = 0.60


def calculate_position_size(rescaled_confidence, sentiment, portfolio_state, commodity):
    total_value = portfolio_state["total_value"]
    cash = portfolio_state["cash"]
    positions = portfolio_state["positions"]

    kelly_fraction = rescaled_confidence - (1 - rescaled_confidence)
    half_kelly = kelly_fraction * 0.5
    raw_allocation = total_value * half_kelly

    checks_passed = []

    max_allocation = MAX_ALLOCATION_PCT * total_value
    allocation = min(raw_allocation, max_allocation)
    if raw_allocation > max_allocation:
        checks_passed.append(
            f"Allocation capped at max per-commodity limit (15% = ${max_allocation:.2f})"
        )
    else:
        checks_passed.append(
            f"Within max per-commodity allocation limit (15% = ${max_allocation:.2f})"
        )

    remaining_cash = cash - allocation
    min_cash_required = MIN_CASH_RESERVE_PCT * total_value
    if remaining_cash < min_cash_required:
        return None, (
            f"Liquidity check failed: remaining cash of ${remaining_cash:.2f} after this trade "
            f"would fall below the required 40% reserve (${min_cash_required:.2f})"
        )
    checks_passed.append(
        f"Liquidity check passed: ${remaining_cash:.2f} cash remains after trade (above 40% reserve)"
    )

    if any(p["commodity"] == commodity for p in positions):
        return None, f"No-doubling-up check failed: a position in {commodity} is already open"
    checks_passed.append(f"No existing open position in {commodity}")

    current_deployed_value = sum(p["position_value_usd"] for p in positions)
    deployment_after_pct = (
        (current_deployed_value + allocation) / total_value * 100 if total_value > 0 else 0.0
    )
    if deployment_after_pct > MAX_TOTAL_DEPLOYMENT_PCT * 100:
        return None, (
            f"Total deployment check failed: this trade would bring total deployment to "
            f"{deployment_after_pct:.1f}%, exceeding the 60% limit"
        )
    checks_passed.append(
        f"Total deployment after trade within 60% limit ({deployment_after_pct:.1f}%)"
    )

    return {
        "recommended_allocation_usd": round(allocation, 2),
        "recommended_allocation_pct": (
            round((allocation / total_value) * 100, 3) if total_value > 0 else 0.0
        ),
        "kelly_fraction": round(kelly_fraction, 4),
        "half_kelly": round(half_kelly, 4),
        "constraint_checks_passed": checks_passed,
    }
