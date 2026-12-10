"""Day-by-day stock projection using First-Expiry-First-Out (FEFO) dispensing.

One pass answers two questions at once:
* when will this facility run out of the medicine (stockout day), and
* which batches will expire before they can be dispensed (projected wastage).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from app.models.schemas import Batch

_EPSILON = 1e-9


@dataclass
class StockProjection:
    stockout_day: int | None  # first day (0 = today) with unmet demand
    wastage: dict[str, int] = field(default_factory=dict)  # batch id -> units expiring unused
    daily_stock: list[float] = field(default_factory=list)  # closing stock per day

    @property
    def total_wastage(self) -> int:
        return sum(self.wastage.values())


def project_stock(batches: list[Batch], daily_demand: list[float], as_of: date) -> StockProjection:
    """Simulate dispensing ``daily_demand`` from ``batches`` in FEFO order.

    O(B log B + H * B) time for B batches and an H-day horizon (B is tiny per pair,
    so this is effectively linear in H); O(B + H) memory.
    """
    live = sorted(
        ([b.id, b.expiry_date, float(b.quantity)] for b in batches if b.quantity > 0),
        key=lambda item: item[1],
    )
    projection = StockProjection(stockout_day=None)

    for day, demand in enumerate(daily_demand):
        today = as_of + timedelta(days=day)
        # 1. Remove anything that has expired by today.
        while live and live[0][1] <= today:
            batch_id, _, remaining = live.pop(0)
            if remaining > _EPSILON:
                projection.wastage[batch_id] = round(remaining)
        # 2. Dispense today's demand from the earliest-expiring batches.
        need = demand
        while need > _EPSILON and live:
            take = min(need, live[0][2])
            live[0][2] -= take
            need -= take
            if live[0][2] <= _EPSILON:
                live.pop(0)
        if need > _EPSILON and projection.stockout_day is None:
            projection.stockout_day = day
        projection.daily_stock.append(round(sum(item[2] for item in live), 2))

    return projection
