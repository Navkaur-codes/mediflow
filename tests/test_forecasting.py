from datetime import date

import pytest

from app.services.forecasting import forecast_demand, holt, recent_trend_pct, weekday_indices

AS_OF = date(2026, 1, 15)


def test_weekday_indices_flat_series_are_one():
    assert weekday_indices([4] * 28, date(2026, 1, 5)) == pytest.approx([1.0] * 7)


def test_weekday_indices_zero_history_defaults_to_one():
    assert weekday_indices([0] * 14, date(2026, 1, 5)) == [1.0] * 7


def test_weekday_indices_capture_low_sundays():
    start = date(2026, 1, 5)  # a Monday
    history = [2 if (i % 7) == 6 else 6 for i in range(28)]
    indices = weekday_indices(history, start)
    assert indices[6] < 0.5 < 1 < indices[0]


def test_holt_on_constant_series_has_no_trend():
    level, trend, std = holt([5.0] * 30)
    assert level == pytest.approx(5.0)
    assert trend == pytest.approx(0.0)
    assert std == pytest.approx(0.0)


def test_holt_handles_empty_series():
    assert holt([]) == (0.0, 0.0, 0.0)


def test_forecast_constant_demand():
    fc = forecast_demand([3] * 90, AS_OF, horizon=30)
    assert len(fc.daily) == 30
    assert all(value == pytest.approx(3.0, abs=0.01) for value in fc.daily)


def test_forecast_follows_rising_demand():
    rising = [1 + i // 10 for i in range(90)]  # 1 → 9 units/day
    fc = forecast_demand(rising, AS_OF, horizon=14)
    assert fc.trend > 0
    assert fc.daily[0] > sum(rising) / len(rising)
    assert fc.trend_pct > 0


def test_forecast_never_negative():
    falling = [max(0, 20 - i) for i in range(90)]
    assert min(forecast_demand(falling, AS_OF, horizon=60).daily) >= 0


@pytest.mark.parametrize(
    ("history", "expected"),
    [
        ([1] * 28 + [2] * 28, 100.0),
        ([2] * 56, 0.0),
        ([0] * 28 + [5] * 28, 0.0),  # undefined growth from zero is reported as 0
        ([1] * 10, 0.0),  # not enough history
    ],
)
def test_recent_trend_pct(history, expected):
    assert recent_trend_pct(history) == expected
