"""Distance helpers for transport constraints."""

from __future__ import annotations

import math

from app.constants import EARTH_RADIUS_KM, ROAD_FACTOR
from app.models.schemas import Facility


def road_distance_km(a: Facility, b: Facility) -> float:
    """Approximate road distance: haversine great-circle distance x road factor. O(1)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a.latitude, a.longitude, b.latitude, b.longitude))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return round(2 * EARTH_RADIUS_KM * math.asin(math.sqrt(h)) * ROAD_FACTOR, 1)


def travel_days(distance_km: float, km_per_day: float) -> int:
    """Whole days needed to deliver (same-day counts as 1). O(1)."""
    return max(1, math.ceil(distance_km / km_per_day))
