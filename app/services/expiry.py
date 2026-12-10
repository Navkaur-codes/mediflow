"""Medicine expiry intelligence: which batches will expire before use, and what to do."""

from __future__ import annotations

from datetime import date

from app.constants import EXPIRY_WINDOW_DAYS
from app.models.schemas import Batch, ExpiryAction, ExpiryRisk, Medicine

DEFAULT_WINDOW_DAYS = EXPIRY_WINDOW_DAYS
_USE_FIRST_FRACTION = 3  # batches in the first third of the window are dispensed first


def choose_action(
    projected_wastage: int, days_to_expiry: int, min_transfer_units: int, window_days: int
) -> ExpiryAction:
    """Pick the expiry action for one batch. O(1)."""
    if projected_wastage >= min_transfer_units:
        return ExpiryAction.REDISTRIBUTE  # another facility can consume it in time
    if projected_wastage > 0 or days_to_expiry <= window_days // _USE_FIRST_FRACTION:
        return ExpiryAction.USE_FIRST  # dispense this batch first (FEFO)
    return ExpiryAction.MONITOR


def assess_expiry(
    batches: list[Batch],
    wastage: dict[str, int],
    medicines: dict[str, Medicine],
    as_of: date,
    min_transfer_units: int,
    window_days: int = DEFAULT_WINDOW_DAYS,
) -> list[ExpiryRisk]:
    """Return batches that expire within the window or are projected to be wasted.

    O(B log B) for B batches (one pass plus a sort by value at risk).
    """
    risks: list[ExpiryRisk] = []
    for batch in batches:
        days_to_expiry = (batch.expiry_date - as_of).days
        wasted = wastage.get(batch.id, 0)
        if wasted == 0 and days_to_expiry > window_days:
            continue
        unit_cost = medicines[batch.medicine_id].unit_cost
        risks.append(
            ExpiryRisk(
                batch_id=batch.id,
                facility_id=batch.facility_id,
                medicine_id=batch.medicine_id,
                quantity=batch.quantity,
                expiry_date=batch.expiry_date,
                days_to_expiry=days_to_expiry,
                projected_wastage=wasted,
                value_at_risk=round(wasted * unit_cost, 2),
                action=choose_action(wasted, days_to_expiry, min_transfer_units, window_days),
            )
        )
    risks.sort(key=lambda r: (-r.value_at_risk, r.days_to_expiry))
    return risks
