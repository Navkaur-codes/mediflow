"""What-if scenarios: a read-only, transformed view over the live repository.

The analytics pipeline runs unchanged on this view, so a stress test uses exactly
the same forecasting, simulation, redistribution and procurement logic as the
live dashboard, and the real data is never modified.
"""

from __future__ import annotations

from datetime import date, timedelta

from app.data.repository import RepositoryReader
from app.models.schemas import (
    Batch,
    Facility,
    Medicine,
    Scenario,
    ScenarioPreset,
    TransferProposal,
    TransferStatus,
)

PRESETS: tuple[ScenarioPreset, ...] = (
    ScenarioPreset(
        id="baseline",
        label="Baseline",
        description="Current data, no stress applied.",
        scenario=Scenario(),
    ),
    ScenarioPreset(
        id="outbreak",
        label="Diarrhoea / fever outbreak",
        description="Demand rises 60% across the network (e.g. monsoon outbreak).",
        scenario=Scenario(demand_multiplier=1.6),
    ),
    ScenarioPreset(
        id="supplier-delay",
        label="Supplier delay",
        description="Every supplier delivery takes 7 days longer.",
        scenario=Scenario(lead_time_offset_days=7),
    ),
    ScenarioPreset(
        id="heatwave",
        label="Heatwave",
        description="Demand +20% and heat-stressed storage shortens shelf life by 15 days.",
        scenario=Scenario(demand_multiplier=1.2, expiry_compression_days=15),
    ),
)


class ScenarioRepository:
    """Applies a :class:`Scenario` lazily on top of another repository. O(1) per read."""

    def __init__(self, base: RepositoryReader, scenario: Scenario) -> None:
        self._base = base
        self._scenario = scenario
        self.version = base.version

    @property
    def as_of(self) -> date:
        return self._base.as_of

    def facilities(self) -> list[Facility]:
        return self._base.facilities()

    def facility(self, facility_id: str) -> Facility | None:
        return self._base.facility(facility_id)

    def medicines(self) -> list[Medicine]:
        return [self._adjust_medicine(m) for m in self._base.medicines()]

    def medicine(self, medicine_id: str) -> Medicine | None:
        medicine = self._base.medicine(medicine_id)
        return self._adjust_medicine(medicine) if medicine else None

    def stocked_pairs(self) -> list[tuple[str, str]]:
        return self._base.stocked_pairs()

    def batches(self, facility_id: str, medicine_id: str) -> list[Batch]:
        shift = timedelta(days=self._scenario.expiry_compression_days)
        return [
            b.model_copy(update={"expiry_date": b.expiry_date - shift}) if shift else b
            for b in self._base.batches(facility_id, medicine_id)
        ]

    def consumption(self, facility_id: str, medicine_id: str) -> list[int]:
        # Scaling the whole history scales level, trend and noise consistently.
        factor = self._scenario.demand_multiplier
        history = self._base.consumption(facility_id, medicine_id)
        return history if factor == 1.0 else [value * factor for value in history]  # type: ignore[misc]

    def transfer_status(self, transfer_id: str) -> TransferStatus:
        return self._base.transfer_status(transfer_id)

    def executed_transfers(self) -> list[TransferProposal]:
        return self._base.executed_transfers()

    def _adjust_medicine(self, medicine: Medicine) -> Medicine:
        offset = self._scenario.lead_time_offset_days
        if not offset:
            return medicine
        return medicine.model_copy(update={"lead_time_days": medicine.lead_time_days + offset})
