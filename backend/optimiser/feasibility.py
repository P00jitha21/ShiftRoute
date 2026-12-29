"""One definition of 'can this cab or escort do both jobs', used by planner, repair and checker."""
from dataclasses import dataclass
from datetime import datetime, timedelta

from backend.geo.distance import drive_min, road_km
from backend.settings import settings


@dataclass(frozen=True)
class Leg:
    start: datetime
    end: datetime
    origin: tuple[float, float]
    destination: tuple[float, float]


def follows(earlier: Leg, later: Leg) -> bool:
    """True if a vehicle can finish `earlier`, drive over and start `later` on time."""
    move = drive_min(road_km(earlier.destination, later.origin), later.start)
    gap = settings()["travel"]["turnaround_min"] + move
    return earlier.end + timedelta(minutes=gap) <= later.start


def fits(busy: list[Leg], new: Leg) -> bool:
    return all(follows(leg, new) or follows(new, leg) for leg in busy)


def escort_leg(leg: Leg, office_point: tuple) -> Leg:
    """Escorts leave from the office and return to it."""
    out = timedelta(minutes=drive_min(road_km(office_point, leg.origin), leg.start))
    back = timedelta(minutes=drive_min(road_km(leg.destination, office_point), leg.end))
    return Leg(leg.start - out, leg.end + back, office_point, office_point)
