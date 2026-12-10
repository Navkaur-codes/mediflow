from datetime import date, timedelta

import pytest

from app.data.seed import FACILITIES, MEDICINES
from app.models.schemas import Batch, RiskLevel, TransferStatus
from app.services.procurement import net_transfers, plan_procurement, plan_purchase
from app.services.redistribution import (
    RedistributionInput,
    donor_capacity,
    propose_transfers,
    receiver_need,
)
from tests.conftest import AS_OF, make_forecast

FACS = {f.id: f for f in FACILITIES}
MEDS = {m.id: m for m in MEDICINES}


def _input(forecasts, batches, wastage=None, facilities=None):
    return RedistributionInput(
        facilities=facilities or FACS,
        medicines=MEDS,
        forecasts={(f.facility_id, f.medicine_id): f for f in forecasts},
        batches=batches,
        wastage=wastage or {},
        as_of=AS_OF,
    )


def _batch(fac, med, qty, days, bid="b"):
    return Batch(
        id=bid, facility_id=fac, medicine_id=med, quantity=qty, expiry_date=AS_OF + timedelta(days=days)
    )


# ------------------------------------------------------------ redistribution
def test_need_and_capacity_formulas():
    amx = MEDS["MED-AMX"]  # lead time 10 days
    short = make_forecast(usable=4, demand=2.0)
    rich = make_forecast(usable=100, demand=2.0, days=None, risk=RiskLevel.LOW)
    assert receiver_need(short, amx, safety_days=7) == 34 - 4
    assert donor_capacity(rich, amx, safety_days=7) == 100 - 48


def test_challenge_scenario_moves_expiring_medicine_x_from_b_to_a(result):
    """Facility A runs out of Medicine X; Facility B has surplus that would expire."""
    a_amx = result.forecasts[("FAC-A", "MED-AMX")]
    assert a_amx.risk_level is RiskLevel.CRITICAL
    assert a_amx.days_to_stockout <= 5
    transfer = next(t for t in result.transfers if t.medicine_id == "MED-AMX" and t.to_facility_id == "FAC-A")
    assert transfer.from_facility_id == "FAC-B"
    assert transfer.wastage_avoided > 0
    assert transfer.arrives_before_stockout


def test_donor_keeps_its_own_safety_stock(result):
    for t in result.transfers:
        donor = result.forecasts[(t.from_facility_id, t.medicine_id)]
        medicine = MEDS[t.medicine_id]
        expiring = sum(
            r.projected_wastage
            for r in result.expiry
            if r.facility_id == donor.facility_id and r.medicine_id == donor.medicine_id
        )
        assert t.quantity <= donor_capacity(donor, medicine, 7) + expiring
        assert donor.risk_level not in (RiskLevel.CRITICAL, RiskLevel.HIGH)


def test_transfers_respect_distance_limit(result, settings):
    assert all(t.distance_km <= settings.max_transfer_distance_km for t in result.transfers)


def test_no_transfer_beyond_max_distance(settings):
    receiver = make_forecast("FAC-F", usable=1, demand=2.0)  # remote facility
    donor = make_forecast("FAC-B", usable=500, demand=1.0, days=None, risk=RiskLevel.LOW)
    batches = {("FAC-B", "MED-AMX"): [_batch("FAC-B", "MED-AMX", 500, 300)]}
    assert propose_transfers(_input([receiver, donor], batches), settings) == []


def test_cold_chain_medicine_needs_cold_chain_at_both_ends(settings):
    warm_b = FACS["FAC-B"].model_copy(update={"has_cold_chain": False})
    receiver = make_forecast("FAC-A", "MED-INS", usable=1, demand=1.0)
    donor = make_forecast("FAC-B", "MED-INS", usable=200, demand=0.5, days=None, risk=RiskLevel.LOW)
    batches = {("FAC-B", "MED-INS"): [_batch("FAC-B", "MED-INS", 200, 300)]}
    blocked = propose_transfers(
        _input([receiver, donor], batches, facilities={**FACS, "FAC-B": warm_b}), settings
    )
    allowed = propose_transfers(_input([receiver, donor], batches), settings)
    assert blocked == [] and len(allowed) == 1


def test_does_not_send_stock_that_would_expire_at_receiver(settings):
    receiver = make_forecast("FAC-A", usable=0, demand=1.0, days=0)
    donor = make_forecast("FAC-B", usable=0, demand=0.1, days=None, risk=RiskLevel.LOW)
    batches = {("FAC-B", "MED-AMX"): [_batch("FAC-B", "MED-AMX", 50, 4)]}
    proposals = propose_transfers(_input([receiver, donor], batches, {"b": 50}), settings)
    # Only ~3 days of shelf life remain after 1 day of transit -> 3 units usable (< min 5).
    assert proposals == []


def test_tiny_transfers_are_skipped(settings):
    receiver = make_forecast("FAC-A", usable=30, demand=2.0, days=12, risk=RiskLevel.HIGH)
    donor = make_forecast("FAC-B", usable=50, demand=2.0, days=None, risk=RiskLevel.LOW)
    batches = {("FAC-B", "MED-AMX"): [_batch("FAC-B", "MED-AMX", 50, 300)]}
    assert propose_transfers(_input([receiver, donor], batches), settings) == []


# --------------------------------------------------------------- procurement
def test_purchase_quantity_matches_reorder_formula(settings):
    amx = MEDS["MED-AMX"]
    forecast = make_forecast(usable=10, demand=2.0, std=0.0)
    plan = plan_purchase(forecast, amx, 0, settings, AS_OF)
    # ROP = 2 * 10 = 20; Q = 2 * (10 + 30) - 10 = 70
    assert plan.reorder_point == 20
    assert plan.quantity == 70
    assert plan.urgency is RiskLevel.CRITICAL  # 10 units < 20 needed over lead time
    assert plan.order_by == AS_OF
    assert plan.estimated_cost == pytest.approx(70 * amx.unit_cost)


def test_incoming_transfer_reduces_order(settings):
    amx = MEDS["MED-AMX"]
    forecast = make_forecast(usable=10, demand=2.0, std=0.0)
    without = plan_purchase(forecast, amx, 0, settings, AS_OF)
    with_transfer = plan_purchase(forecast, amx, 15, settings, AS_OF)
    assert with_transfer.quantity == without.quantity - 15


def test_no_order_when_well_stocked(settings):
    forecast = make_forecast(usable=500, demand=2.0, days=None, risk=RiskLevel.LOW)
    assert plan_purchase(forecast, MEDS["MED-AMX"], 0, settings, AS_OF) is None


def test_no_order_without_demand(settings):
    forecast = make_forecast(usable=0, demand=0.0)
    assert plan_purchase(forecast, MEDS["MED-AMX"], 0, settings, AS_OF) is None


def test_upcoming_reorder_is_medium_with_future_date(settings):
    forecast = make_forecast(usable=26, demand=2.0, std=0.0, days=13, risk=RiskLevel.HIGH)
    plan = plan_purchase(forecast, MEDS["MED-AMX"], 0, settings, AS_OF)
    assert plan.urgency is RiskLevel.MEDIUM
    assert plan.order_by == AS_OF + timedelta(days=3)


def test_net_transfers_count_only_approved(result, settings):
    t = result.transfers[0]
    assert t.status is TransferStatus.PENDING_APPROVAL
    assert net_transfers(result.transfers) == {}  # nothing approved yet
    approved = [t.model_copy(update={"status": TransferStatus.APPROVED})]
    net = net_transfers(approved)
    assert net[(t.to_facility_id, t.medicine_id)] == t.quantity
    assert net[(t.from_facility_id, t.medicine_id)] == -t.quantity
    plans = plan_procurement(result.forecasts, MEDS, result.transfers, settings, AS_OF)
    ranks = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    assert [ranks.index(p.urgency.value) for p in plans] == sorted(
        ranks.index(p.urgency.value) for p in plans
    )


def test_dataset_is_deterministic():
    from app.data.seed import build_dataset

    first, second = build_dataset(as_of=date(2026, 3, 1)), build_dataset(as_of=date(2026, 3, 1))
    assert first.batches == second.batches
    assert first.consumption == second.consumption


def test_allocation_follows_shelf_life_caps_batch_by_batch(settings):
    # Receiver uses 2/day: the short-dated lot can only cover (6 - 1 transit) x 2 = 10 units,
    # so the rest must come from the long-dated lot, and the donor's lots are debited exactly so.
    receiver = make_forecast("FAC-A", usable=0, demand=2.0, days=0)
    donor = make_forecast("FAC-B", usable=200, demand=0.5, days=None, risk=RiskLevel.LOW)
    batches = {
        ("FAC-B", "MED-AMX"): [
            _batch("FAC-B", "MED-AMX", 50, 6, bid="short"),
            _batch("FAC-B", "MED-AMX", 150, 300, bid="long"),
        ]
    }
    (proposal,) = propose_transfers(_input([receiver, donor], batches, {"short": 47}), settings)
    assert [(a.batch_id, a.quantity) for a in proposal.allocations] == [("short", 10), ("long", 24)]
    assert proposal.quantity == 34 and proposal.wastage_avoided == 10
