"""In-memory repository.

All reads go through this class so the storage layer can later be swapped for a
real database (PostgreSQL, Firestore, ...) without touching the analytics code.
A monotonically increasing ``version`` lets callers cache derived analytics.
"""

from __future__ import annotations

from collections import defaultdict
from threading import Lock

from app.data.seed import Dataset
from app.models.schemas import Batch, Facility, Medicine, TransferStatus


class InventoryRepository:
    def __init__(self, dataset: Dataset) -> None:
        self._data = dataset
        self._facilities = {f.id: f for f in dataset.facilities}
        self._medicines = {m.id: m for m in dataset.medicines}
        self._batches_by_key: dict[tuple[str, str], list[Batch]] = defaultdict(list)
        for batch in dataset.batches:
            self._batches_by_key[(batch.facility_id, batch.medicine_id)].append(batch)
        self._decisions: dict[str, TransferStatus] = {}
        self._lock = Lock()
        self.version = 1

    @property
    def as_of(self):
        return self._data.as_of

    # ---------------------------------------------------------------- reads
    def facilities(self) -> list[Facility]:
        return list(self._facilities.values())

    def medicines(self) -> list[Medicine]:
        return list(self._medicines.values())

    def facility(self, facility_id: str) -> Facility | None:
        return self._facilities.get(facility_id)

    def medicine(self, medicine_id: str) -> Medicine | None:
        return self._medicines.get(medicine_id)

    def stocked_pairs(self) -> list[tuple[str, str]]:
        """(facility_id, medicine_id) pairs that have consumption history."""
        return list(self._data.consumption.keys())

    def batches(self, facility_id: str, medicine_id: str) -> list[Batch]:
        return list(self._batches_by_key.get((facility_id, medicine_id), ()))

    def consumption(self, facility_id: str, medicine_id: str) -> list[int]:
        return list(self._data.consumption.get((facility_id, medicine_id), ()))

    # ------------------------------------------------------------ decisions
    def transfer_status(self, transfer_id: str) -> TransferStatus:
        return self._decisions.get(transfer_id, TransferStatus.PENDING_APPROVAL)

    def set_transfer_status(self, transfer_id: str, status: TransferStatus) -> None:
        with self._lock:
            self._decisions[transfer_id] = status
