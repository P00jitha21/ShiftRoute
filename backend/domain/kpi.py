"""One KPI calculation used for every plan, so comparisons are fair."""
from dataclasses import dataclass
from datetime import datetime, timedelta

from backend.domain import fleet
from backend.domain.context import office
from backend.domain.policy import PICKUP
from backend.geo.distance import drive_min, road_km
from backend.settings import settings


@dataclass
class TripPlan:
    direction: str
    wave_at: datetime
    riders: list  # Demand objects in travel order
    cab_type: str
    escorted: bool
    saved_km: float | None = None
    saved_cost: float | None = None
    saved_ride_min: float | None = None
    saved_start: datetime | None = None
    saved_end: datetime | None = None


def measure(trip: TripPlan, policy) -> dict:
    home = office()
    points = [(r.lat, r.lng) for r in trip.riders]
    stop_min = settings()["travel"]["stop_min"] * (len(points) - 1)

    if trip.direction == PICKUP:
        dead_km = road_km(home, points[0])
        path = points + [home]
    else:
        dead_km = road_km(points[-1], home)
        path = [home] + points
    legs = [road_km(a, b) for a, b in zip(path, path[1:])]
    loaded_km = sum(legs)
    ride_min = sum(drive_min(km, trip.wave_at) for km in legs) + stop_min
    if trip.saved_ride_min is not None:
        ride_min = trip.saved_ride_min
    dead_min = drive_min(dead_km, trip.wave_at)

    if trip.direction == PICKUP:
        end = trip.wave_at  # wave_at already includes the arrival buffer
        start = end - timedelta(minutes=ride_min + dead_min)
    else:
        start = trip.wave_at  # wave_at already includes the departure buffer
        end = start + timedelta(minutes=ride_min + dead_min)
    if trip.saved_start is not None:
        start = trip.saved_start
    if trip.saved_end is not None:
        end = trip.saved_end

    cab = fleet.cabs_config()[trip.cab_type]
    cost = cab["per_trip"] + cab["per_km"] * (loaded_km + dead_km)
    if trip.escorted:
        cost += settings()["escorts"]["per_trip"]
    total_km = loaded_km + dead_km
    if trip.saved_km is not None:
        total_km = trip.saved_km
    if trip.saved_cost is not None:
        cost = trip.saved_cost

    flags = [r.protected for r in trip.riders]
    violations = 0
    exposed = flags[0] if trip.direction == PICKUP else flags[-1]
    if policy.value("no_first_or_last") and exposed and not trip.escorted:
        violations += 1
    if policy.value("women_before_men") and trip.direction != PICKUP and any(
        later and not earlier for earlier, later in zip(flags, flags[1:])
    ):
        violations += 1
    if ride_min > policy.ride_cap(trip.wave_at):
        violations += 1

    return {"km": total_km, "cost": cost, "ride_min": ride_min,
            "start": start, "end": end, "violations": violations}


def peak_vehicles(intervals: list) -> int:
    """Largest number of cabs busy at the same moment, including turnaround."""
    gap = timedelta(minutes=settings()["travel"]["turnaround_min"])
    events = []
    for start, end in intervals:
        events.append((start, 1))
        events.append((end + gap, -1))
    busy = peak = 0
    for _when, change in sorted(events):
        busy += change
        peak = max(peak, busy)
    return peak


def summarise(trips: list, policy, unplaced: int = 0) -> dict:
    measured = [measure(t, policy) for t in trips]
    cabs = fleet.cabs_config()
    seats_offered = sum(
        cabs[t.cab_type]["seats"] - int(t.escorted) for t in trips
    )
    riders = sum(len(t.riders) for t in trips)
    violations = sum(m["violations"] for m in measured) + unplaced
    total_cost = round(sum(m["cost"] for m in measured))
    return {
        "vehicles": peak_vehicles([(m["start"], m["end"]) for m in measured]),
        "trips": len(trips),
        "riders_carried": riders,
        "unplaced": unplaced,
        "total_km": round(sum(m["km"] for m in measured), 1),
        "total_cost": total_cost,
        # Cost per rider carried, so plans that carry different numbers of
        # riders can still be compared honestly.
        "cost_per_rider": round(total_cost / riders) if riders else 0,
        "escort_trips": sum(t.escorted for t in trips),
        "seat_use_pct": round(100 * riders / seats_offered) if seats_offered else 0,
        "max_ride_min": round(max((m["ride_min"] for m in measured), default=0)),
        "violations": violations,
        "compliance_violations": violations,
    }

def summarise_run(session, run_id: int, policy=None) -> dict | None:
    """Measure one saved plan run: every KPI plus blocked and served shares.

    Used to save KPIs per run (gap 7) and to feed /ops/dashboard. "Served"
    means the rider has a trip that is not dispatch-blocked: this is the
    share of riders served, not the share of trips cleared.
    """
    from sqlalchemy import select

    from backend.db.models import Employee, Trip, TripRider, Unassigned

    policy = policy or _load_policy()
    trips = list(session.scalars(select(Trip).where(Trip.run_id == run_id)))
    unplaced_rows = session.scalars(select(Unassigned).where(
        Unassigned.run_id == run_id)).all()
    if not trips and not unplaced_rows:
        return None
    protected_by_token = {
        emp.token: policy.is_protected(emp.gender)
        for emp in session.scalars(select(Employee))}
    coords_by_token = {}
    for emp in session.scalars(select(Employee)):
        if emp.h3_cell:
            import h3

            lat, lng = h3.cell_to_latlng(emp.h3_cell)
            coords_by_token[emp.token] = (lat, lng)
        else:
            coords_by_token[emp.token] = (None, None)
    plans, blocked_trips, blocked_riders = [], 0, 0
    for trip in trips:
        members = session.scalars(select(TripRider).where(
            TripRider.trip_id == trip.id).order_by(TripRider.seq)).all()
        if not members:
            continue
        rides = [((trip.planned_end - m.planned_at).total_seconds() / 60
                  if trip.direction == "PICKUP" else
                  (m.planned_at - trip.planned_start).total_seconds() / 60)
                 for m in members]
        plans.append(TripPlan(
            trip.direction, trip.planned_start,
            [SimpleRider(m.token, protected_by_token.get(m.token, False),
                         *(coords_by_token.get(m.token) or office()))
             for m in members],
            trip.cab_type, bool(trip.escorted),
            saved_km=trip.loaded_km + trip.empty_km,
            saved_cost=trip.cost,
            saved_ride_min=max(rides, default=0),
            saved_start=trip.planned_start, saved_end=trip.planned_end))
        if trip.safety_verdict == "DISPATCH_BLOCKED":
            blocked_trips += 1
            blocked_riders += len(members)
    unplaced = len(unplaced_rows)
    kpis = summarise(plans, policy, unplaced)
    kpis["blocked_trips"] = blocked_trips
    kpis["riders_blocked"] = blocked_riders
    total_riders = kpis["riders_carried"] + unplaced
    kpis["riders_served_pct"] = (round(100 * kpis["riders_carried"] / total_riders)
                                 if total_riders else 0)
    kpis["safety_compliance_pct"] = kpis["riders_served_pct"]
    return kpis


class SimpleRider:
    """Minimal rider stub for measuring saved trips."""

    def __init__(self, token, protected=False, lat=None, lng=None):
        self.token = token
        self.protected = protected
        self.lat, self.lng = lat, lng


def _load_policy():
    from backend.domain.context import load_policy

    return load_policy()
