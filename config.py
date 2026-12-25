"""Runtime settings, read once from the environment / .env file."""

import os

from dotenv import load_dotenv

load_dotenv()

SIMULATION = "simulation"
PAPER = "paper"


def _choice(name, default, allowed):
    value = os.getenv(name, default).strip().lower()
    if value not in allowed:
        raise ValueError(f"{name} must be one of {sorted(allowed)}, got {value!r}")
    return value


# simulation: fills are simulated at the latest yfinance price, no broker needed.
# paper: orders go to an IBKR paper account through TWS. Live accounts are refused.
BROKER_MODE = _choice("BROKER_MODE", SIMULATION, {SIMULATION, PAPER})

# Applies to the scheduler, which never waits for keyboard input. When false it
# records signals but does not trade them. run_pipeline.py always asks.
AUTO_APPROVE = _choice("AUTO_APPROVE", "true", {"true", "false"}) == "true"

# Simulated trades fill this much worse than the quoted price, on the way in and out,
# to stand in for the spread and commissions.
SIMULATED_COST_PER_SIDE = 0.0005

# A sentiment result older than this can no longer produce a trade.
MAX_SENTIMENT_AGE_HOURS = 24

# Headlines published longer ago than this are not shown to the LLM.
MAX_HEADLINE_AGE_HOURS = 72
