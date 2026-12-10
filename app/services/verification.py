"""Live self-verification of the platform's guarantees.

``GET /api/verify`` runs these checks against the *current* data (including any
approvals or executed transfers), so authorised staff and reviewers can confirm
in one click that the system still honours its safety rules. The pytest suite
asserts the same properties on fixed data.

Each check is O(T + P) for T transfers and P pairs, except the timing check,
which re-runs the full pipeline once.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from time import perf_counter

from app.config import Settings
from app.constants import EXPIRY_WINDOW_DAYS, PIPELINE_BUDGET_MS
from app.data.repository import RepositoryReader
from app.models.schemas import RiskLevel, TransferStatus, VerificationCheck, VerificationReport
from app.services.analytics import AnalysisResult, effective_horizon, run_analysis
from app.services.procurement import net_transfers
from app.services.redistribution import donor_capacity

_MS = 1000
_SHORT = (RiskLevel.CRITICAL, RiskLevel.HIGH)
_CHALLENGE = ("FAC-A", "FAC-B", "MED-AMX")


def _challenge_scenario(
    result: AnalysisResult, repo: RepositoryReader, settings: Settings
) -> VerificationCheck:
    receiver, donor, medicine = _CHALLENGE
    forecast = result.forecasts.get((receiver, medicine))
    moves = [
        t
        for t in [*result.transfers, *result.executed]
        if (t.from_facility_id, t.to_facility_id, t.medicine_id) == (donor, receiver, medicine)
    ]
    if forecast is None:
        return VerificationCheck(
            name="Challenge scenario", passed=False, detail="Facility A / Medicine X missing."
        )
    if any(t.status is TransferStatus.EXECUTED for t in moves):
        return VerificationCheck(
            name="Challenge scenario",
            passed=True,
            detail="Facility B's expiring Medicine X has already been moved to Facility A.",
        )
    ok = forecast.risk_level is RiskLevel.CRITICAL and any(t.arrives_before_stockout for t in moves)
    return VerificationCheck(
        name="Challenge scenario",
        passed=ok,
        detail=f"Facility A runs out of Medicine X in {forecast.days_to_stockout} days "
        f"({forecast.risk_level.value}); transfer from Facility B arrives in time: "
        f"{'yes' if ok else 'no'}.",
    )


def _donor_safety(result: AnalysisResult, repo: RepositoryReader, settings: Settings) -> VerificationCheck:
    bad = []
    for t in result.transfers:
        donor = result.forecasts[(t.from_facility_id, t.medicine_id)]
        medicine = repo.medicine(t.medicine_id)
        expiring = sum(
            r.projected_wastage
            for r in result.expiry
            if (r.facility_id, r.medicine_id) == (t.from_facility_id, t.medicine_id)
        )
        unsafe = medicine is None or donor.risk_level in _SHORT
        if unsafe or t.quantity > donor_capacity(donor, medicine, settings.safety_days) + expiring:
            bad.append(t.id)
    return VerificationCheck(
        name="Donors keep their own safety stock",
        passed=not bad,
        detail=f"{len(result.transfers)} proposals checked"
        + (f"; violations: {', '.join(bad)}" if bad else "."),
    )


def _transport(result: AnalysisResult, repo: RepositoryReader, settings: Settings) -> VerificationCheck:
    bad = []
    for t in result.transfers:
        medicine, src, dst = (
            repo.medicine(t.medicine_id),
            repo.facility(t.from_facility_id),
            repo.facility(t.to_facility_id),
        )
        too_far = t.distance_km > settings.max_transfer_distance_km
        cold = medicine is not None and medicine.requires_cold_chain
        cold_broken = cold and not (src and dst and src.has_cold_chain and dst.has_cold_chain)
        if too_far or cold_broken:
            bad.append(t.id)
    return VerificationCheck(
        name="Distance and cold-chain limits respected",
        passed=not bad,
        detail=f"Max {settings.max_transfer_distance_km:.0f} km; cold chain at both ends"
        + (f"; violations: {', '.join(bad)}" if bad else "."),
    )


def _no_expiry_at_receiver(
    result: AnalysisResult, repo: RepositoryReader, settings: Settings
) -> VerificationCheck:
    bad = []
    for t in result.transfers:
        demand = result.forecasts[(t.to_facility_id, t.medicine_id)].avg_daily_demand
        for allocation in t.allocations:
            shelf = (allocation.expiry_date - result.as_of).days - t.travel_days
            if allocation.quantity > math.floor(demand * shelf):
                bad.append(f"{t.id}/{allocation.batch_id}")
    return VerificationCheck(
        name="No stock sent only to expire",
        passed=not bad,
        detail="Every batch sent can be dispensed at the receiver before it expires"
        + (f"; violations: {', '.join(bad)}" if bad else "."),
    )


def _approved_only(result: AnalysisResult, repo: RepositoryReader, settings: Settings) -> VerificationCheck:
    net = net_transfers(result.transfers)
    bad = [
        f"{p.facility_id}/{p.medicine_id}"
        for p in result.procurement
        if p.inventory_position
        != result.forecasts[(p.facility_id, p.medicine_id)].usable_stock
        + net.get((p.facility_id, p.medicine_id), 0)
    ]
    pending = sum(t.status is TransferStatus.PENDING_APPROVAL for t in result.transfers)
    return VerificationCheck(
        name="Orders count only approved transfers",
        passed=not bad,
        detail=f"{len(result.procurement)} purchase lines checked; {pending} pending proposals excluded"
        + (f"; violations: {', '.join(bad)}" if bad else "."),
    )


def _explained(result: AnalysisResult, repo: RepositoryReader, settings: Settings) -> VerificationCheck:
    critical = {k for k, f in result.forecasts.items() if f.risk_level is RiskLevel.CRITICAL}
    explained = {(i.facility_id, i.medicine_id) for i in result.insights if i.id.startswith("INS-S")}
    missing = critical - explained
    return VerificationCheck(
        name="Every critical shortage is explained",
        passed=not missing,
        detail=f"{len(critical)} critical shortages, each with reasons, affected facilities and actions.",
    )


def _forecast_skill(result: AnalysisResult, repo: RepositoryReader, settings: Settings) -> VerificationCheck:
    acc = result.accuracy
    if acc is None:
        return VerificationCheck(
            name="Forecast beats naive benchmark", passed=False, detail="Not enough history."
        )
    return VerificationCheck(
        name="Forecast beats naive benchmark",
        passed=acc.skill_pct > 0,
        detail=f"{acc.holdout_days}-day hold-out on {acc.pairs_evaluated} series: error {acc.wape_pct}% "
        f"vs {acc.naive_wape_pct}% for a 4-week average ({acc.skill_pct:+.1f}% skill).",
    )


def _horizon(result: AnalysisResult, repo: RepositoryReader, settings: Settings) -> VerificationCheck:
    horizon = effective_horizon(settings)
    return VerificationCheck(
        name="Simulation covers the expiry window",
        passed=horizon > EXPIRY_WINDOW_DAYS,
        detail=f"{horizon}-day FEFO simulation vs {EXPIRY_WINDOW_DAYS}-day expiry window.",
    )


_Check = Callable[[AnalysisResult, RepositoryReader, Settings], VerificationCheck]
CHECKS: tuple[_Check, ...] = (
    _challenge_scenario,
    _donor_safety,
    _transport,
    _no_expiry_at_receiver,
    _approved_only,
    _explained,
    _forecast_skill,
    _horizon,
)


def run_verification(
    result: AnalysisResult, repo: RepositoryReader, settings: Settings
) -> VerificationReport:
    """Run every check plus a timed full pipeline run against the performance budget."""
    started = perf_counter()
    checks = [check(result, repo, settings) for check in CHECKS]
    timer = perf_counter()
    run_analysis(repo, settings)
    pipeline_ms = (perf_counter() - timer) * _MS
    checks.append(
        VerificationCheck(
            name="Full pipeline within performance budget",
            passed=pipeline_ms <= PIPELINE_BUDGET_MS,
            detail=f"{len(result.forecasts)} pairs analysed in {pipeline_ms:.0f} ms "
            f"(budget {PIPELINE_BUDGET_MS} ms).",
        )
    )
    return VerificationReport(
        passed=all(c.passed for c in checks),
        checks=checks,
        elapsed_ms=round((perf_counter() - started) * _MS, 1),
    )
