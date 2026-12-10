"""Deterministic simulated supply-chain dataset.

The data is synthetic but shaped like a real district health network: facilities
of different sizes, WHO essential medicines with lead times and cold-chain needs,
90 days of daily consumption (trend + weekly seasonality + noise) and stock held
in batches with expiry dates.

The challenge's worked example is embedded verbatim:

=============  ==========  ==========  ==========
Medicine       Facility A  Facility B  Facility C
=============  ==========  ==========  ==========
X Amoxicillin   5 units    100 units    20 units
Y ORS          80 units     10 units    15 units
Z Paracetamol  20 units     15 units   120 units
=============  ==========  ==========  ==========
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.models.schemas import Batch, Facility, FacilityType, Medicine

RANDOM_SEED = 42

FACILITIES: tuple[Facility, ...] = (
    Facility(
        id="FAC-A",
        name="Facility A · City District Hospital",
        type=FacilityType.DISTRICT_HOSPITAL,
        district="Central",
        latitude=30.90,
        longitude=75.85,
        has_cold_chain=True,
    ),
    Facility(
        id="FAC-B",
        name="Facility B · Riverside CHC",
        type=FacilityType.CHC,
        district="West",
        latitude=30.95,
        longitude=75.60,
        has_cold_chain=True,
    ),
    Facility(
        id="FAC-C",
        name="Facility C · Hillview CHC",
        type=FacilityType.CHC,
        district="East",
        latitude=30.70,
        longitude=76.10,
        has_cold_chain=True,
    ),
    Facility(
        id="FAC-D",
        name="Greenfield PHC",
        type=FacilityType.PHC,
        district="North",
        latitude=31.10,
        longitude=75.95,
        has_cold_chain=True,
    ),
    Facility(
        id="FAC-E",
        name="Lakeside PHC",
        type=FacilityType.PHC,
        district="South-West",
        latitude=30.80,
        longitude=75.70,
        has_cold_chain=False,
    ),
    Facility(
        id="FAC-F",
        name="Remote Valley PHC",
        type=FacilityType.PHC,
        district="Hills",
        latitude=32.05,
        longitude=76.45,
        has_cold_chain=True,
    ),
)

MEDICINES: tuple[Medicine, ...] = (
    Medicine(
        id="MED-AMX",
        name="Amoxicillin 500 mg (Medicine X)",
        category="Antibiotic",
        unit="strip",
        unit_cost=18.0,
        lead_time_days=10,
        is_critical=True,
    ),
    Medicine(
        id="MED-ORS",
        name="ORS sachet (Medicine Y)",
        category="Rehydration",
        unit="sachet",
        unit_cost=4.5,
        lead_time_days=7,
        is_critical=True,
    ),
    Medicine(
        id="MED-PCM",
        name="Paracetamol 500 mg (Medicine Z)",
        category="Analgesic",
        unit="strip",
        unit_cost=6.0,
        lead_time_days=7,
    ),
    Medicine(
        id="MED-INS",
        name="Human Insulin 40 IU/ml",
        category="Antidiabetic",
        unit="vial",
        unit_cost=145.0,
        lead_time_days=14,
        requires_cold_chain=True,
        is_critical=True,
    ),
    Medicine(
        id="MED-OXY",
        name="Oxytocin 10 IU injection",
        category="Maternal health",
        unit="ampoule",
        unit_cost=12.0,
        lead_time_days=12,
        requires_cold_chain=True,
        is_critical=True,
    ),
    Medicine(
        id="MED-MET",
        name="Metformin 500 mg",
        category="Antidiabetic",
        unit="strip",
        unit_cost=9.0,
        lead_time_days=10,
    ),
    Medicine(
        id="MED-AML",
        name="Amlodipine 5 mg",
        category="Antihypertensive",
        unit="strip",
        unit_cost=7.5,
        lead_time_days=10,
    ),
    Medicine(
        id="MED-SAL",
        name="Salbutamol inhaler",
        category="Respiratory",
        unit="inhaler",
        unit_cost=95.0,
        lead_time_days=21,
        is_critical=True,
    ),
    Medicine(
        id="MED-ZNC",
        name="Zinc 20 mg dispersible",
        category="Paediatric",
        unit="strip",
        unit_cost=5.0,
        lead_time_days=7,
    ),
    Medicine(
        id="MED-IFA",
        name="Iron-Folic Acid tablets",
        category="Maternal health",
        unit="strip",
        unit_cost=3.0,
        lead_time_days=10,
    ),
)

# Baseline daily units per medicine for a mid-sized (CHC) facility.
_BASE_DAILY_DEMAND = {
    "MED-AMX": 1.2,
    "MED-ORS": 1.5,
    "MED-PCM": 2.5,
    "MED-INS": 0.8,
    "MED-OXY": 0.6,
    "MED-MET": 2.0,
    "MED-AML": 1.8,
    "MED-SAL": 0.4,
    "MED-ZNC": 1.0,
    "MED-IFA": 2.2,
}
_FACILITY_SCALE = {"FAC-A": 1.8, "FAC-B": 1.0, "FAC-C": 1.0, "FAC-D": 0.6, "FAC-E": 0.5, "FAC-F": 0.5}
# Monday … Sunday multipliers, indexed by date.weekday() (Monday=0, Sunday=6).
_WEEKDAY_FACTOR = (1.10, 1.05, 1.05, 1.00, 1.05, 0.85, 0.60)


@dataclass(frozen=True)
class _Scenario:
    """Hand-crafted stock position: (daily rate, trend, [(qty, days to expiry)])."""

    rate: float
    trend: float
    batches: tuple[tuple[int, int], ...]


# The challenge example (plus tuned rates so the story plays out as described).
_SCENARIOS: dict[tuple[str, str], _Scenario] = {
    ("FAC-A", "MED-AMX"): _Scenario(1.3, 0.10, ((5, 200),)),
    ("FAC-B", "MED-AMX"): _Scenario(1.2, 0.0, ((60, 25), (40, 300))),
    ("FAC-C", "MED-AMX"): _Scenario(0.5, 0.0, ((20, 180),)),
    ("FAC-A", "MED-ORS"): _Scenario(0.9, 0.0, ((80, 240),)),
    ("FAC-B", "MED-ORS"): _Scenario(1.8, 0.45, ((10, 150),)),
    ("FAC-C", "MED-ORS"): _Scenario(0.8, 0.0, ((15, 100),)),
    ("FAC-A", "MED-PCM"): _Scenario(3.0, 0.05, ((20, 300),)),
    ("FAC-B", "MED-PCM"): _Scenario(2.5, 0.0, ((15, 260),)),
    ("FAC-C", "MED-PCM"): _Scenario(1.2, 0.0, ((70, 18), (50, 320))),
}


@dataclass
class Dataset:
    as_of: date
    facilities: list[Facility]
    medicines: list[Medicine]
    batches: list[Batch]
    consumption: dict[tuple[str, str], list[int]] = field(default_factory=dict)


def _daily_series(rng: random.Random, rate: float, trend: float, days: int, start: date) -> list[int]:
    series: list[int] = []
    for i in range(days):
        day = start + timedelta(days=i)
        growth = 1.0 + trend * (i / days)
        expected = rate * growth * _WEEKDAY_FACTOR[day.weekday()]
        noisy = rng.gauss(expected, max(0.35, expected * 0.3))
        series.append(max(0, round(noisy)))
    return series


def _random_scenario(rng: random.Random, facility: Facility, medicine: Medicine) -> _Scenario:
    rate = _BASE_DAILY_DEMAND[medicine.id] * _FACILITY_SCALE[facility.id] * rng.uniform(0.75, 1.25)
    trend = rng.choice((-0.1, 0.0, 0.0, 0.1, 0.25))
    cover_days = rng.choice((12, 20, 35, 50, 70, 110, 150, 200))
    total = max(3, round(rate * cover_days))
    batch_count = 1 if total < 30 else rng.choice((1, 2, 2, 3))
    batches = []
    remaining = total
    for b in range(batch_count):
        qty = remaining if b == batch_count - 1 else round(remaining * rng.uniform(0.3, 0.6))
        remaining -= qty
        batches.append((qty, rng.choice((15, 30, 45, 90, 180, 270, 365))))
    return _Scenario(rate, trend, tuple(batches))


def build_dataset(as_of: date | None = None, history_days: int = 90) -> Dataset:
    """Generate the full simulated dataset. Same ``as_of`` -> identical data."""
    as_of = as_of or date.today()
    rng = random.Random(RANDOM_SEED)  # noqa: S311 - reproducible simulation, not security
    start = as_of - timedelta(days=history_days)
    batches: list[Batch] = []
    consumption: dict[tuple[str, str], list[int]] = {}

    for facility in FACILITIES:
        for medicine in MEDICINES:
            if medicine.requires_cold_chain and not facility.has_cold_chain:
                continue  # facility cannot store this medicine
            key = (facility.id, medicine.id)
            scenario = _SCENARIOS.get(key) or _random_scenario(rng, facility, medicine)
            consumption[key] = _daily_series(rng, scenario.rate, scenario.trend, history_days, start)
            for n, (qty, expiry_in) in enumerate(scenario.batches, start=1):
                batches.append(
                    Batch(
                        id=f"{facility.id[-1]}-{medicine.id[4:]}-{n:02d}",
                        facility_id=facility.id,
                        medicine_id=medicine.id,
                        quantity=qty,
                        expiry_date=as_of + timedelta(days=expiry_in),
                    )
                )

    return Dataset(
        as_of=as_of,
        facilities=list(FACILITIES),
        medicines=list(MEDICINES),
        batches=batches,
        consumption=consumption,
    )
