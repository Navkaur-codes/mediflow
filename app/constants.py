"""Named business constants (no magic numbers in the services).

Values that operators may want to tune per deployment live in :mod:`app.config`
(environment-driven). Everything here is a fixed modelling choice, documented
once and imported wherever it is used.
"""

from __future__ import annotations

from typing import Final

# --------------------------------------------------------------- forecasting
# Smoothing parameters chosen by back-testing on the simulated network: heavier
# smoothing beats the naive benchmark because daily medicine counts are noisy.
HOLT_ALPHA: Final = 0.05  # level smoothing
HOLT_BETA: Final = 0.05  # trend smoothing
HOLT_PHI: Final = 0.8  # trend damping per step (keeps long-range forecasts conservative)
TREND_WINDOW_DAYS: Final = 28  # "last 4 weeks vs previous 4 weeks" trend
BACKTEST_HOLDOUT_DAYS: Final = 14  # days held out to measure forecast accuracy
NAIVE_WINDOW_DAYS: Final = 28  # naive benchmark: mean of the last 4 weeks

# ---------------------------------------------------------------------- risk
MEDIUM_RISK_COVER_DAYS: Final = 30  # stockout within this many days = MEDIUM
RISK_TIME_PRESSURE_WEIGHT: Final = 80  # max score points from time pressure
RISK_CLINICAL_POINTS: Final = 10  # added for critical essential medicines
RISK_VOLATILITY_POINTS: Final = 10  # max points from demand volatility
PLANNING_WINDOW_DAYS: Final = 30  # window used for the headline daily demand
STOCKOUT_ALERT_DAYS: Final = 7  # "stockouts within 7 days" KPI

# -------------------------------------------------------------------- expiry
EXPIRY_WINDOW_DAYS: Final = 90  # batches expiring within this window are reported
EXPIRY_KPI_DAYS: Final = 30  # "expires within 30 days" KPI
HIGH_VALUE_WASTAGE_INR: Final = 500  # wastage above this value is a HIGH insight

# --------------------------------------------------------------- procurement
REORDER_LOOKAHEAD_DAYS: Final = 7  # also flag items hitting the reorder point within a week
RISING_TREND_PCT: Final = 10  # trend above this is called out in explanations

# ----------------------------------------------------------------------- geo
EARTH_RADIUS_KM: Final = 6371.0
ROAD_FACTOR: Final = 1.3  # roads are longer than straight lines

# ----------------------------------------------------------------- assistant
MAX_FACTS_PER_SECTION: Final = 12
ASSISTANT_LIST_ITEMS: Final = 5

# ------------------------------------------------------------- verification
PIPELINE_BUDGET_MS: Final = 250  # full analytics run must finish within this budget
