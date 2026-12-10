"""Demand forecasting.

Model: Holt's linear exponential smoothing (level + damped trend) on a
de-seasonalised series, re-seasonalised with day-of-week indices. It is light
enough to run for every facility x medicine pair on each data refresh, needs no
training step and reacts to rising demand (e.g. a diarrhoea outbreak driving ORS
use). :func:`backtest` measures it out of sample against a naive benchmark.

Complexity: O(n + h) time and O(n + h) memory per series, for n days of history
and an h-day horizon.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from statistics import fmean, pstdev

from app.constants import (
    BACKTEST_HOLDOUT_DAYS,
    HOLT_ALPHA,
    HOLT_BETA,
    HOLT_PHI,
    NAIVE_WINDOW_DAYS,
    TREND_WINDOW_DAYS,
)

DAYS_PER_WEEK = 7


@dataclass(frozen=True)
class DemandForecast:
    daily: list[float]
    level: float
    trend: float
    residual_std: float
    trend_pct: float


@dataclass(frozen=True)
class BacktestResult:
    """Absolute errors over the hold-out window, for the model and the naive benchmark."""

    model_abs_error: float
    naive_abs_error: float
    actual_total: float
    days: int

    @property
    def mae(self) -> float:
        return self.model_abs_error / self.days

    @property
    def wape_pct(self) -> float | None:
        """Weighted absolute percentage error (robust to zero-demand days)."""
        return self.model_abs_error / self.actual_total * 100 if self.actual_total > 0 else None


def weekday_indices(history: list[float], start: date) -> list[float]:
    """Multiplicative seasonal index per weekday (Monday=0). Defaults to 1.0. O(n)."""
    overall = fmean(history) if history else 0.0
    if overall <= 0:
        return [1.0] * DAYS_PER_WEEK
    buckets: list[list[float]] = [[] for _ in range(DAYS_PER_WEEK)]
    for offset, value in enumerate(history):
        buckets[(start + timedelta(days=offset)).weekday()].append(value)
    indices = []
    for bucket in buckets:
        mean = fmean(bucket) if bucket else 0.0
        indices.append(mean / overall if mean > 0 else 1.0)
    return indices


def holt(
    series: list[float], alpha: float = HOLT_ALPHA, beta: float = HOLT_BETA
) -> tuple[float, float, float]:
    """Return (level, trend, one-step residual std) after smoothing ``series``. O(n)."""
    if not series:
        return 0.0, 0.0, 0.0
    level, trend = series[0], 0.0
    residuals: list[float] = []
    for value in series[1:]:
        predicted = level + trend
        residuals.append(value - predicted)
        new_level = alpha * value + (1 - alpha) * predicted
        trend = beta * (new_level - level) + (1 - beta) * trend
        level = new_level
    return level, trend, pstdev(residuals) if len(residuals) > 1 else 0.0


def recent_trend_pct(history: list[float], window: int = TREND_WINDOW_DAYS) -> float:
    """% change of the last ``window`` days versus the ``window`` days before. O(window)."""
    if len(history) < 2 * window:
        return 0.0
    previous = sum(history[-2 * window : -window])
    recent = sum(history[-window:])
    if previous == 0:
        return 0.0
    return round((recent - previous) / previous * 100, 1)


def forecast_demand(history: list[float], as_of: date, horizon: int) -> DemandForecast:
    """Forecast daily demand for ``horizon`` days starting at ``as_of``. O(n + horizon)."""
    start = as_of - timedelta(days=len(history))
    indices = weekday_indices(history, start)
    deseasonalised = [
        value / indices[(start + timedelta(days=i)).weekday()] for i, value in enumerate(history)
    ]
    level, trend, residual_std = holt(deseasonalised)
    # Damp the trend so a short spike does not explode long-range forecasts.
    daily = []
    damped_trend = 0.0
    for step in range(1, horizon + 1):
        damped_trend += trend * (HOLT_PHI**step)
        weekday = (as_of + timedelta(days=step - 1)).weekday()
        daily.append(round(max(0.0, (level + damped_trend) * indices[weekday]), 3))
    return DemandForecast(
        daily=daily, level=level, trend=trend, residual_std=residual_std, trend_pct=recent_trend_pct(history)
    )


def backtest(
    history: list[float], as_of: date, holdout: int = BACKTEST_HOLDOUT_DAYS
) -> BacktestResult | None:
    """Fit on all but the last ``holdout`` days, then score the forecast on them.

    The naive benchmark repeats the mean of the 4 weeks before the hold-out. Returns
    None when there is not enough history. O(n).
    """
    if len(history) < holdout + NAIVE_WINDOW_DAYS:
        return None
    train, actual = history[:-holdout], history[-holdout:]
    cutoff = as_of - timedelta(days=holdout)
    predicted = forecast_demand(train, cutoff, holdout).daily
    naive = fmean(train[-NAIVE_WINDOW_DAYS:])
    return BacktestResult(
        model_abs_error=sum(abs(p - a) for p, a in zip(predicted, actual, strict=True)),
        naive_abs_error=sum(abs(naive - a) for a in actual),
        actual_total=float(sum(actual)),
        days=holdout,
    )
