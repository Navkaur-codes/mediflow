from datetime import date, timedelta

import pytest

from app.data.seed import MEDICINES
from app.models.schemas import Batch, ExpiryAction, RiskLevel
from app.services.expiry import assess_expiry, choose_action
from app.services.risk import classify_risk, risk_score, severity_rank
from app.services.simulation import project_stock

AS_OF = date(2026, 1, 15)


def _batch(batch_id: str, qty: int, expires_in: int) -> Batch:
    return Batch(
        id=batch_id,
        facility_id="FAC-A",
        medicine_id="MED-AMX",
        quantity=qty,
        expiry_date=AS_OF + timedelta(days=expires_in),
    )


# ---------------------------------------------------------------- simulation
def test_stockout_day_with_constant_demand():
    projection = project_stock([_batch("b1", 10, 365)], [2.0] * 30, AS_OF)
    assert projection.stockout_day == 5  # days 0-4 fully served, day 5 short
    assert projection.total_wastage == 0
    assert projection.daily_stock[:3] == [8.0, 6.0, 4.0]


def test_no_stockout_when_stock_lasts():
    assert project_stock([_batch("b1", 100, 365)], [1.0] * 30, AS_OF).stockout_day is None


def test_expired_units_are_wasted_and_cause_earlier_stockout():
    projection = project_stock([_batch("old", 10, 3)], [1.0] * 10, AS_OF)
    assert projection.wastage == {"old": 7}
    assert projection.stockout_day == 3


def test_fefo_uses_earliest_expiry_first():
    batches = [_batch("late", 10, 300), _batch("early", 5, 10)]
    projection = project_stock(batches, [1.0] * 20, AS_OF)
    assert projection.wastage == {}  # early batch fully consumed before day 10


def test_empty_stock_runs_out_today():
    assert project_stock([], [1.0], AS_OF).stockout_day == 0


# ---------------------------------------------------------------------- risk
@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (None, RiskLevel.LOW),
        (3, RiskLevel.CRITICAL),
        (10, RiskLevel.CRITICAL),
        (15, RiskLevel.HIGH),
        (25, RiskLevel.MEDIUM),
        (45, RiskLevel.LOW),
    ],
)
def test_classify_risk(days, expected):
    assert classify_risk(days, lead_time_days=10, safety_days=7) is expected


def test_risk_score_bounds_and_ordering():
    urgent = risk_score(1, 10, 7, is_critical=True, coefficient_of_variation=2.0)
    relaxed = risk_score(30, 10, 7, is_critical=False, coefficient_of_variation=0.1)
    assert 0 <= relaxed < urgent <= 100
    assert risk_score(None, 10, 7, True, 1.0) == 0


def test_severity_rank_orders_critical_first():
    levels = sorted(RiskLevel, key=severity_rank)
    assert levels[0] is RiskLevel.CRITICAL and levels[-1] is RiskLevel.LOW


# -------------------------------------------------------------------- expiry
@pytest.mark.parametrize(
    ("wasted", "days", "expected"),
    [
        (20, 10, ExpiryAction.REDISTRIBUTE),
        (2, 60, ExpiryAction.USE_FIRST),
        (0, 20, ExpiryAction.USE_FIRST),
        (0, 80, ExpiryAction.MONITOR),
    ],
)
def test_choose_action(wasted, days, expected):
    assert choose_action(wasted, days, min_transfer_units=5, window_days=90) is expected


def test_assess_expiry_values_and_filters():
    medicines = {m.id: m for m in MEDICINES}
    batches = [_batch("soon", 50, 10), _batch("far", 50, 300)]
    risks = assess_expiry(batches, {"soon": 30}, medicines, AS_OF, min_transfer_units=5)
    assert [r.batch_id for r in risks] == ["soon"]
    assert risks[0].value_at_risk == pytest.approx(30 * medicines["MED-AMX"].unit_cost)
    assert risks[0].action is ExpiryAction.REDISTRIBUTE
