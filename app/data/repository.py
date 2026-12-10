"""In-memory repository.

All reads go through this class so the storage layer can later be swapped for a
real database (PostgreSQL, Firestore, ...) without touching the analytics code.
A monotonically increasing ``version`` lets callers cache derived analytics: it
is bumped on every write (decision or executed transfer), so dashboards,
procurement and insights always reflect the latest human decisions.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime
from threading import RLock
from typing import Protocol

from app.data.seed import Dataset
from app.models.schemas import (
    AuditAction,
    AuditEntry,
    Batch,
    Facility,
    Medicine,
    TransferProposal,
    TransferStatus,
)


class TransferStateError(Exception):
    """Raised when a transfer is not in a state that allows the requested action."""


class RepositoryReader(Protocol):
    """Read-only view used by the analytics pipeline (real data or a what-if scenario)."""

    version: int

    @property
    def as_of(self) -> date: ...
    def facilities(self) -> list[Facility]: ...
    def medicines(self) -> list[Medicine]: ...
    def facility(self, facility_id: str) -> Facility | None: ...
    def medicine(self, medicine_id: str) -> Medicine | None: ...
    def stocked_pairs(self) -> list[tuple[str, str]]: ...
    def batches(self, facility_id: str, medicine_id: str) -> list[Batch]: ...
    def consumption(self, facility_id: str, medicine_id: str) -> list[int]: ...
    def transfer_status(self, transfer_id: str) -> TransferStatus: ...
    def executed_transfers(self) -> list[TransferProposal]: ...


class InventoryRepository:
    """Thread-safe in-memory store. Reads are O(1) dictionary lookups."""

    def __init__(self, dataset: Dataset) -> None:
        self._data = dataset
        self._facilities = {f.id: f for f in dataset.facilities}
        self._medicines = {m.id: m for m in dataset.medicines}
        self._batches_by_key: dict[tuple[str, str], list[Batch]] = defaultdict(list)
        for batch in dataset.batches:
            self._batches_by_key[(batch.facility_id, batch.medicine_id)].append(batch)
        self._decisions: dict[str, TransferStatus] = {}
        self._executed: dict[str, TransferProposal] = {}
        self._audit: list[AuditEntry] = []
        self._lock = RLock()
        self.version = 1

    @property
    def as_of(self) -> date:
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

    def transfer_status(self, transfer_id: str) -> TransferStatus:
        if transfer_id in self._executed:
            return TransferStatus.EXECUTED
        return self._decisions.get(transfer_id, TransferStatus.PENDING_APPROVAL)

    def executed_transfers(self) -> list[TransferProposal]:
        return list(self._executed.values())

    def audit_log(self) -> list[AuditEntry]:
        """Most recent decision first."""
        return list(reversed(self._audit))

    # --------------------------------------------------------------- writes
    def record_decision(
        self, proposal: TransferProposal, approve: bool, actor: str, note: str | None
    ) -> None:
        """Approve or reject a pending/approved/rejected proposal (executed ones are final)."""
        with self._lock:
            if proposal.id in self._executed:
                raise TransferStateError("Transfer already executed; decisions are final.")
            status = TransferStatus.APPROVED if approve else TransferStatus.REJECTED
            self._decisions[proposal.id] = status
            action = AuditAction.APPROVED if approve else AuditAction.REJECTED
            self._append_audit(action, proposal, actor, note)
            self.version += 1

    def execute_transfer(self, proposal: TransferProposal, actor: str, note: str | None) -> TransferProposal:
        """Move stock batch by batch, exactly once.

        Idempotent by design: a transfer can only be executed from APPROVED, and
        once executed its id is final, so a retried request cannot move stock twice.
        Units are capped at what each donor batch still holds. O(A + B) for A
        allocations and B batches at the donor.
        """
        with self._lock:
            if proposal.id in self._executed:
                raise TransferStateError("Transfer already executed.")
            if self._decisions.get(proposal.id) is not TransferStatus.APPROVED:
                raise TransferStateError("Only an approved transfer can be executed.")
            donor_key = (proposal.from_facility_id, proposal.medicine_id)
            receiver_key = (proposal.to_facility_id, proposal.medicine_id)
            donor_batches = {b.id: b for b in self._batches_by_key[donor_key]}
            moved = 0
            for allocation in proposal.allocations:
                source = donor_batches.get(allocation.batch_id)
                take = min(allocation.quantity, source.quantity if source else 0)
                if source is None or take <= 0:
                    continue
                donor_batches[source.id] = source.model_copy(update={"quantity": source.quantity - take})
                self._batches_by_key[receiver_key].append(
                    Batch(
                        id=f"{source.id}>{proposal.to_facility_id[-1]}",
                        facility_id=proposal.to_facility_id,
                        medicine_id=proposal.medicine_id,
                        quantity=take,
                        expiry_date=source.expiry_date,
                    )
                )
                moved += take
            if moved == 0:
                raise TransferStateError("Donor stock is no longer available for this transfer.")
            self._batches_by_key[donor_key] = [b for b in donor_batches.values() if b.quantity > 0]
            executed = proposal.model_copy(update={"status": TransferStatus.EXECUTED, "quantity": moved})
            self._executed[proposal.id] = executed
            self._decisions.pop(proposal.id, None)
            self._append_audit(AuditAction.EXECUTED, executed, actor, note)
            self.version += 1
            return executed

    def _append_audit(
        self, action: AuditAction, proposal: TransferProposal, actor: str, note: str | None
    ) -> None:
        self._audit.append(
            AuditEntry(
                id=len(self._audit) + 1,
                timestamp=datetime.now(UTC),
                action=action,
                transfer_id=proposal.id,
                actor=actor,
                note=note,
                quantity=proposal.quantity,
                from_facility_id=proposal.from_facility_id,
                to_facility_id=proposal.to_facility_id,
                medicine_id=proposal.medicine_id,
            )
        )
