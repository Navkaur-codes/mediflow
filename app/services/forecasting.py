"""Demand forecasting.

Model: Holt's linear exponential smoothing (level + trend) on a de-seasonalised
series, re-seasonalised with day-of-week indices. It is light enough to run for
every facility x medicine pair on each data refresh, needs no training step and
reacts to rising demand (e.g. a diarrhoea outbreak driving ORS use).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from statistics import fmean, pstdev

ALPHA = 0.15  # level smoothing (daily data is noisy)
BETA = 0.1  # trend smoothing
PHI = 0.9  # trend damping per step (keeps long-range forecasts conservative)
_MIN_RATE = 0.0


@dataclass(frozen=True)
class DemandForecast:
    daily: list[float]
    level: float
    trend: float
    residual_std: float
    trend_pct: float


def weekday_indices(history: list[int], start: date) -> list[float]:
    """Multiplicative seasonal index per weekday (Monday=0). Defaults to 1.0."""
    overall = fmean(history) if history else 0.0
    if overall <= 0:
        return [1.0] * 7
    buckets: list[list[int]] = [[] for _ in range(7)]
    for offset, value in enumerate(history):
        buckets[(start + timedelta(days=offset)).weekday()].append(value)
    return [fmean(b) / overall if b and fmean(b) > 0 else 1.0 for b in buckets]


def holt(series: list[float], alpha: float = ALPHA, beta: float = BETA) -> tuple[float, float, float]:
    """Return (level, trend, residual std) after smoothing ``series``."""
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


def recent_trend_pct(history: list[int], window: int = 28) -> float:
    """% change of the last ``window`` days versus the ``window`` days before."""
    if len(history) < 2 * window:
        return 0.0
    previous = sum(history[-2 * window : -window])
    recent = sum(history[-window:])
    if previous == 0:
        return 0.0
    return round((recent - previous) / previous * 100, 1)


def forecast_demand(history: list[int], as_of: date, horizon: int) -> DemandForecast:
    """Forecast daily demand for ``horizon`` days starting at ``as_of``."""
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
        damped_trend += trend * (PHI**step)
        weekday = (as_of + timedelta(days=step - 1)).weekday()
        daily.append(round(max(_MIN_RATE, (level + damped_trend) * indices[weekday]), 3))
    return DemandForecast(
        daily=daily, level=level, trend=trend, residual_std=residual_std, trend_pct=recent_trend_pct(history)
    )
