"""The rules of the historical test, fixed before any results were seen.

Changing these (or the prompt) after looking at the results, to make them better,
would invalidate the test.
"""

from datetime import date, time

# Gemma 4's knowledge ends in January 2025. Earlier dates would test its memory.
START_DATE = date(2025, 2, 1)

# Scores use headlines seen by 09:00 New York time. Trades happen at the 09:30 open
# and are measured to the next day's open.
DECISION_TIME_ET = time(9, 0)

GDELT_MAX_RECORDS = 75

# Every strategy holds at most 15% per commodity (signals/sizer.py) and pays this for
# each dollar bought or sold.
COST_PER_SIDE = 0.0005

MOMENTUM_DAYS = 20

SIGNIFICANCE = 0.05
MIN_SHIFT_DAYS = 5  # the comparison skips shifts too small to break the link to news
BOOTSTRAP_SAMPLES = 2000
BOOTSTRAP_BLOCK_DAYS = 5

# With less data than this, the report draws no conclusion.
MIN_DAYS = 60
MIN_SCORES = 200
