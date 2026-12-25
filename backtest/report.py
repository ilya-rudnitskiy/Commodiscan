"""Writes the results: report.md, summary.json, daily_returns.csv, a chart and the README block."""

import json
import math
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.ticker import PercentFormatter

from backtest import settings
from llm.ollama_client import MODEL

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "backtest" / "results"
README = ROOT / "README.md"

INK, MUTED, GRID = "#191919", "#666666", "#e7e7e7"
COLORS = {"CommodiScan": "#257de0", "Buy and hold": "#f47230", "Momentum": "#00b894"}


def _missing(value):
    return value is None or math.isnan(value)


def pct(value, digits=1, sign=False):
    return "n/a" if _missing(value) else f"{value * 100:{'+' if sign else ''}.{digits}f}%"


def num(value, digits=2, sign=False):
    return "n/a" if _missing(value) else f"{value:{'+' if sign else ''}.{digits}f}"


def draw_chart(daily, path):
    growth = (1 + daily).cumprod() - 1
    growth.index = pd.to_datetime(growth.index)
    fig, ax = plt.subplots(figsize=(9, 4.6), dpi=160)
    for name in reversed(list(daily.columns)):  # CommodiScan on top
        ax.plot(growth.index, growth[name], color=COLORS[name], linewidth=2, label=name,
                solid_capstyle="round")
    ax.axhline(0, color=MUTED, linewidth=0.8)
    ax.yaxis.set_major_formatter(PercentFormatter(1.0))
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.spines[:].set_visible(False)
    ax.tick_params(colors=MUTED, length=0)
    locator = matplotlib.dates.AutoDateLocator(maxticks=7)
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(matplotlib.dates.ConciseDateFormatter(locator))
    ax.set_title("Cumulative return after costs", loc="left", color=INK, fontsize=12, pad=30)
    handles, labels = ax.get_legend_handles_labels()
    ax.legend(handles[::-1], labels[::-1], loc="lower left", bbox_to_anchor=(0, 1), ncols=3,
              frameon=False, labelcolor=MUTED, borderaxespad=0.2, handlelength=1.4)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def _partial_note(result):
    missing = result["coverage"]["not_collected"]
    if not missing:
        return ""
    return (f"> **Partial run:** {missing:,} of {result['coverage']['planned']:,} planned "
            "commodity-days are not collected yet, so these numbers can change.\n\n")


def _strategy_table(result):
    lines = ["| | Return | Sharpe | Worst drop | Average invested | Entries |",
             "|---|---|---|---|---|---|"]
    for name, s in result["strategies"].items():
        lines.append(f"| {name} | {pct(s['total_return'], sign=True)} | {num(s['sharpe'])} | "
                     f"{pct(s['max_drawdown'])} | {pct(s['average_invested'], 0)} | {s['trades']} |")
    return "\n".join(lines)


def readme_block(result):
    low, high = result["hit_rate_interval"]
    return (
        f"{_partial_note(result)}**Result:** {result['verdict']}\n\n"
        f"{result['scores']:,} scores over {result['days']} trading days, "
        f"{result['first_day']} to {result['last_day']}. Bullish and bearish calls were right "
        f"{pct(result['hit_rate'])} of the time (95% interval {pct(low)} to {pct(high)}); always "
        f"saying \"up\" would have been right {pct(result['always_up_hit_rate'])} of the time. "
        f"Correlation with the next-day return: {num(result['ic'], 3, True)} "
        f"(p = {num(result['p_value'], 3)}).\n\n"
        f"{_strategy_table(result)}\n\n"
        "![Cumulative return after costs](backtest/results/returns.png)\n\n"
        "[Full report](backtest/results/report.md)"
    )


def full_report(result):
    c, (low, high) = result["coverage"], result["ic_interval"]
    hit_low, hit_high = result["hit_rate_interval"]
    counts = result["sentiment_counts"]
    commodities = "\n".join(
        f"| {name} | {v['scores']} | {num(v['ic'], 3, True)} | {pct(v['hit_rate'])} |"
        for name, v in result["by_commodity"].items())
    bands = "\n".join(
        f"| {b['band']} | {b['calls']} | {pct(b['mean_confidence'])} | {pct(b['hit_rate'])} |"
        for b in result["calibration"])
    costs = "\n".join(
        f"| {name} | " + " | ".join(num(v) for v in by_cost.values()) + " |"
        for name, by_cost in result["sharpe_by_cost_bps"].items())
    return f"""# CommodiScan historical test

{_partial_note(result)}**{result['verdict']}**

Model `{MODEL}`, {result['first_day']} to {result['last_day']}. The rules are in `backtest/settings.py`.

## Do the scores predict the next day?

| Measure | Result | 95% interval |
|---|---|---|
| Correlation of score with next-day return (main test) | {num(result['ic'], 3, True)} | {num(low, 3, True)} to {num(high, 3, True)} |
| p-value: chance of doing this well on the wrong dates | {num(result['p_value'], 3)} | |
| Bullish and bearish calls that were right ({result['calls']:,} calls) | {pct(result['hit_rate'])} | {pct(hit_low)} to {pct(hit_high)} |
| Always saying "up" on the same calls | {pct(result['always_up_hit_rate'])} | |

Calls: {counts['bullish']:,} bullish, {counts['bearish']:,} bearish, {counts['neutral']:,} neutral.

| Commodity | Scores | Correlation | Right calls |
|---|---|---|---|
{commodities}

The per-commodity rows are descriptive. Picking the best one afterwards is not evidence.

## Would trading on them have worked?

{_strategy_table(result)}

![Cumulative return after costs](returns.png)

Sharpe ratio at different costs per side:

| | 0 bps | 5 bps (used) | 10 bps | 20 bps |
|---|---|---|---|---|
{costs}

## Is confidence a real probability?

Half-Kelly sizing assumes that a confidence of 0.70 means being right 70% of the time.

| Confidence | Calls | Average confidence | Actually right |
|---|---|---|---|
{bands}

## Data

| Commodity-days | |
|---|---|
| Planned | {c['planned']:,} |
| Scored | {c['scored']:,} |
| Too few headlines to score | {c['too_few_headlines']:,} |
| Not collected | {c['not_collected']:,} |
| Scored as neutral because the answer was invalid | {c['unparseable_answers']:,} |

## Limits

- The strategy is re-decided once a day at the open. The live system checks every 30 minutes and also uses a 5% stop-loss, an 8% take-profit and a 24-hour cooldown, which are not simulated.
- Every strategy holds at most 15% per commodity, and trades only on days with a score. Idle cash earns nothing.
- Costs are an assumed {settings.COST_PER_SIDE * 1e4:g} basis points per side. Small accounts can pay more because of minimum commissions.
- GDELT may be missing headlines for older dates, and its set of sources differs from NewsAPI's.
- Prices are for the ETFs, not the commodities themselves.
"""


def _json_safe(value):
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return None if isinstance(value, float) and math.isnan(value) else value


def write_results(result, daily):
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "report.md").write_text(full_report(result), encoding="utf-8")
    (RESULTS_DIR / "summary.json").write_text(
        json.dumps(_json_safe(result), indent=2) + "\n", encoding="utf-8")
    daily.to_csv(RESULTS_DIR / "daily_returns.csv", index_label="day", float_format="%.8f")
    draw_chart(daily, RESULTS_DIR / "returns.png")

    readme = README.read_text(encoding="utf-8")
    block = f"<!-- backtest:start -->\n{readme_block(result)}\n<!-- backtest:end -->"
    readme = re.sub(r"<!-- backtest:start -->.*?<!-- backtest:end -->", lambda _: block, readme,
                    flags=re.DOTALL)
    README.write_text(readme, encoding="utf-8")
