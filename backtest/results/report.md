# CommodiScan historical test

> **Partial run:** 1 of 1,904 planned commodity-days are not collected yet, so these numbers can change.

**There is no reliable evidence that the scores predict next-day moves.**

Model `gemma4:e4b`, 2025-02-03 to 2026-12-23. The rules are in `backtest/settings.py`.

## Do the scores predict the next day?

| Measure | Result | 95% interval |
|---|---|---|
| Correlation of score with next-day return (main test) | +0.036 | -0.018 to +0.086 |
| p-value: chance of doing this well on the wrong dates | 0.060 | |
| Bullish and bearish calls that were right (1,400 calls) | 52.4% | 49.7% to 55.0% |
| Always saying "up" on the same calls | 53.5% | |

Calls: 1,055 bullish, 352 bearish, 334 neutral.

| Commodity | Scores | Correlation | Right calls |
|---|---|---|---|
| WTI Crude Oil | 455 | +0.050 | 54.2% |
| Natural Gas | 428 | -0.017 | 49.6% |
| Gold | 444 | +0.109 | 53.0% |
| Copper | 414 | -0.005 | 52.7% |

The per-commodity rows are descriptive. Picking the best one afterwards is not evidence.

## Would trading on them have worked?

The live trading code was replayed hour by hour over the same period: same sizing, limits, stop-loss, take-profit and cooldown. Every trade is in `trades.csv`.

Starting from $10,000, the replay ended with $12,141 after 178 closed trades (96 by stop-loss, 82 by take-profit): 46.1% were profitable, and the average trade made +0.87%. 3 positions were still open at the end.

| | Return | Sharpe | Worst drop | Average invested |
|---|---|---|---|---|
| CommodiScan | +21.4% | 1.01 | -10.1% | 43% |
| Buy and hold | +22.3% | 0.84 | -11.6% | 60% |
| Momentum | +14.1% | 0.72 | -7.4% | 32% |

![Cumulative return after costs](returns.png)

Sharpe ratio at different costs per side (the results use 0.05%):

| | 0.00% | 0.05% | 0.10% | 0.20% |
|---|---|---|---|---|
| CommodiScan | 1.08 | 1.01 | 0.94 | 0.50 |
| Buy and hold | 0.84 | 0.84 | 0.84 | 0.84 |
| Momentum | 0.79 | 0.72 | 0.64 | 0.50 |

## Is confidence a real probability?

Half-Kelly sizing assumes that a confidence of 0.70 means being right 70% of the time.

| Confidence | Calls | Average confidence | Actually right |
|---|---|---|---|
| 0.0-0.6 | 1 | 55.0% | 0.0% |
| 0.6-0.7 | 25 | 64.8% | 52.0% |
| 0.7-0.8 | 602 | 74.9% | 48.5% |
| 0.8-1.0 | 772 | 85.6% | 55.6% |

## Data

| Commodity-days | |
|---|---|
| Planned | 1,904 |
| Scored | 1,741 |
| Too few headlines to score | 162 |
| Not collected | 1 |
| Scored as neutral because the answer was invalid | 38 |

## Limits

- Commodities are scored once a day, before the open. The live system scores them again every 30 minutes, so it can react to news during the day.
- Prices are sampled once an hour (92% of days; otherwise only at the open and close). The live system checks for exits every 10 minutes.
- Costs are an assumed 0.05% per side, and orders always fill. Idle cash earns nothing.
- Buy and hold and momentum keep 15% in each commodity they hold, reset daily; only changes in what they hold are charged costs.
- GDELT may be missing headlines for older dates, and its set of sources differs from NewsAPI's.
- Prices are for the ETFs, not the commodities themselves.
