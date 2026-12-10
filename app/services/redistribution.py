"""Smart resource redistribution.

Greedy matcher that moves surplus stock from facilities that can spare it to
facilities facing a predicted stockout, most urgent first.

Rules
-----
* A donor keeps enough for its own lead time + 2x safety buffer; only the
  excess *plus* units it would otherwise waste to expiry can be donated.
* Donors that are themselves at HIGH/CRITICAL risk never donate.
* Earliest-expiring batches move first, but only as many units as the receiver
  can actually dispense before that batch expires (after travel time).
* Transport constraints: max road distance and cold-chain capability.
* Output is a *proposal* (PENDING_APPROVAL) for authorised personnel.

Complexity per medicine with F facilities and B batches: O(B log B) to sort donor
lots plus O(R * D * L) greedy matching (R receivers, D donors, L lots per donor),
which is far below 1 ms for a district network.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

from app.config import Settings
from app.models.schemas import (
    Batch,
    BatchAllocation,
    Facility,
    Medicine,
    RiskLevel,
    StockForecast,
    TransferProposal,
)
from app.services.geo import road_distance_km, travel_days

_SHORT = (RiskLevel.CRITICAL, RiskLevel.HIGH)


@dataclass
class _Lot:
    batch: Batch
    available: int
    wasted: int  # units of this batch the donor would let expire


@dataclass
class _Donor:
    facility: Facility
    lots: list[_Lot] = field(default_factory=list)

    @property
    def available(self) -> int:
        return sum(lot.available for lot in self.lots)

    @property
    def expiring_available(self) -> int:
        return sum(min(lot.available, lot.wasted) for lot in self.lots)


@dataclass(frozen=True)
class RedistributionInput:
    facilities: dict[str, Facility]
    medicines: dict[str, Medicine]
    forecasts: dict[tuple[str, str], StockForecast]
    batches: dict[tuple[str, str], list[Batch]]
    wastage: dict[str, int]
    as_of: date


def receiver_need(forecast: StockForecast, medicine: Medicine, safety_days: int) -> int:
    """Units required to bridge the gap until a normal order can arrive."""
    target = math.ceil(forecast.avg_daily_demand * (medicine.lead_time_days + safety_days))
    return max(0, target - forecast.usable_stock)


def donor_capacity(forecast: StockForecast, medicine: Medicine, safety_days: int) -> int:
    """Units a facility can give away without endangering its own supply."""
    keep = math.ceil(forecast.avg_daily_demand * (medicine.lead_time_days + 2 * safety_days))
    return max(0, forecast.usable_stock - keep)


def _build_donor(
    data: RedistributionInput, forecast: StockForecast, medicine: Medicine, settings: Settings
) -> _Donor:
    key = (forecast.facility_id, forecast.medicine_id)
    batches = sorted(data.batches.get(key, []), key=lambda b: b.expiry_date)
    wasted_total = sum(data.wastage.get(b.id, 0) for b in batches)
    budget = donor_capacity(forecast, medicine, settings.safety_days) + wasted_total
    donor = _Donor(facility=data.facilities[forecast.facility_id])
    for batch in batches:
        if budget <= 0:
            break
        if batch.expiry_date <= data.as_of:
            continue
        take = min(budget, batch.quantity)
        budget -= take
        donor.lots.append(_Lot(batch, take, data.wastage.get(batch.id, 0)))
    return donor


def _transport_ok(
    src: Facility, dst: Facility, medicine: Medicine, distance: float, settings: Settings
) -> bool:
    within_range = distance <= settings.max_transfer_distance_km
    cold_chain_ok = not medicine.requires_cold_chain or (src.has_cold_chain and dst.has_cold_chain)
    return within_range and cold_chain_ok


_Plan = list[tuple[_Lot, int]]


def _allocate(donor: _Donor, receiver: StockForecast, need: int, days_in_transit: int, as_of: date) -> _Plan:
    """Plan units to take from each ``donor`` lot, earliest expiry first. O(L)."""
    plan: _Plan = []
    remaining = need
    for lot in donor.lots:
        if remaining <= 0:
            break
        shelf_days = (lot.batch.expiry_date - as_of).days - days_in_transit
        usable_by_receiver = math.floor(receiver.avg_daily_demand * shelf_days)
        take = min(lot.available, remaining, max(0, usable_by_receiver))
        if take > 0:
            plan.append((lot, take))
            remaining -= take
    return plan


def _commit(plan: _Plan) -> None:
    """Apply exactly the planned quantities so later receivers see the true donor stock."""
    for lot, take in plan:
        lot.available -= take
        lot.wasted = max(0, lot.wasted - take)


def propose_transfers(data: RedistributionInput, settings: Settings) -> list[TransferProposal]:
    """Match surplus to shortage for every medicine, most urgent receiver first."""
    proposals: list[TransferProposal] = []
    by_medicine: dict[str, list[StockForecast]] = {}
    for forecast in data.forecasts.values():
        by_medicine.setdefault(forecast.medicine_id, []).append(forecast)

    for medicine_id, forecasts in by_medicine.items():
        medicine = data.medicines[medicine_id]
        receivers = sorted(
            (f for f in forecasts if f.risk_level in _SHORT and f.avg_daily_demand > 0),
            key=lambda f: f.days_to_stockout if f.days_to_stockout is not None else 10**6,
        )
        donors = {
            f.facility_id: _build_donor(data, f, medicine, settings)
            for f in forecasts
            if f.risk_level not in _SHORT
        }
        for receiver in receivers:
            proposals.extend(_match_receiver(data, receiver, medicine, donors, settings))
    return proposals


def _match_receiver(
    data: RedistributionInput,
    receiver: StockForecast,
    medicine: Medicine,
    donors: dict[str, _Donor],
    settings: Settings,
) -> list[TransferProposal]:
    need = receiver_need(receiver, medicine, settings.safety_days)
    dst = data.facilities[receiver.facility_id]
    candidates = []
    for donor in donors.values():
        distance = road_distance_km(donor.facility, dst)
        if donor.available > 0 and _transport_ok(donor.facility, dst, medicine, distance, settings):
            candidates.append((donor, distance))
    # Prefer donors whose stock would otherwise expire, then the closest one.
    candidates.sort(key=lambda c: (-c[0].expiring_available, c[1]))

    proposals = []
    for donor, distance in candidates:
        if need <= 0:
            break
        days = travel_days(distance, settings.road_km_per_day)
        plan = _allocate(donor, receiver, need, days, data.as_of)
        qty = sum(take for _, take in plan)
        if qty < settings.min_transfer_units:
            continue
        _commit(plan)
        need -= qty
        proposals.append(_proposal(receiver, medicine, donor.facility, dst, plan, distance, days))
    return proposals


def _proposal(
    receiver: StockForecast,
    medicine: Medicine,
    src: Facility,
    dst: Facility,
    plan: _Plan,
    distance: float,
    days: int,
) -> TransferProposal:
    qty = sum(take for _, take in plan)
    avoided = sum(min(take, lot.wasted) for lot, take in plan)
    stockout = receiver.days_to_stockout
    in_time = stockout is None or days <= stockout
    when = f"in {stockout} days" if stockout is not None else "later in the horizon"
    rationale = (
        f"{dst.name} is projected to run out of {medicine.name} {when} while a new "
        f"order takes {medicine.lead_time_days} days. {src.name} can spare {qty} {medicine.unit}s"
        + (f", {avoided} of which would otherwise expire unused" if avoided else "")
        + f". Road distance {distance:.0f} km (~{days} day transit)."
    )
    return TransferProposal(
        id=f"TR-{medicine.id[4:]}-{src.id[-1]}{dst.id[-1]}",
        medicine_id=medicine.id,
        from_facility_id=src.id,
        to_facility_id=dst.id,
        quantity=qty,
        batch_ids=[lot.batch.id for lot, _ in plan],
        allocations=[
            BatchAllocation(batch_id=lot.batch.id, quantity=take, expiry_date=lot.batch.expiry_date)
            for lot, take in plan
        ],
        distance_km=distance,
        travel_days=days,
        arrives_before_stockout=in_time,
        wastage_avoided=avoided,
        stockout_days_averted=round(qty / receiver.avg_daily_demand),
        rationale=rationale,
    )
