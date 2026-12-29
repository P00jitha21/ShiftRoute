"""One costing rule shared by planning and repair: the cab's final return leg.

A cab whose last trip of the day is a drop ends at the employee's doorstep,
not at the office. That final return to base is real empty running and is
costed here, so optimised plans and the manual baseline (which always
included the return) are directly comparable.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import PlanRun, PiiVault, RosterAssignment, Trip, TripRider
from backend.domain.context import load_policy, office
from backend.geo.distance import road_km
from backend.ingest.loader import decrypt
from backend.settings import settings


def _last_stop_point(session: Session, trip: Trip, policy) -> tuple | None:
    """Where the cab stands at the end of the trip: the last rider's stop."""
    row = session.execute(
        select(TripRider.token, RosterAssignment.shift_code)
        .join(RosterAssignment, (RosterAssignment.token == TripRider.token)
              & (RosterAssignment.service_date == trip.planned_start.date()))
        .where(TripRider.trip_id == trip.id)
        .order_by(TripRider.seq.desc()).limit(1)).first()
    if row is None:
        return None
    token, shift_code = row
    vault = session.get(PiiVault, token)
    if vault is None:
        return None
    source = vault.home_enc if policy.is_doorstep(shift_code, trip.direction) \
        else vault.pickup_enc
    point = decrypt(source)
    return (point[0], point[1]) if isinstance(point, list) else None


def add_return_legs(session: Session, run_id: int, policy=None) -> float:
    """Cost every cab's final return to the office. Returns km added.

    Called once after a run's trips are saved (planner and repair alike):
    for each cab whose last trip is a drop, the distance from the last stop
    back to the office is added to that trip's empty_km and cost.
    """
    policy = policy or load_policy()
    home = office()
    added = 0.0
    trips = session.scalars(select(Trip).where(
        Trip.run_id == run_id, Trip.vehicle_no.is_not(None))).all()
    last_by_vehicle = {}
    for trip in trips:
        current = last_by_vehicle.get(trip.vehicle_no)
        if current is None or trip.planned_start >= current.planned_start:
            last_by_vehicle[trip.vehicle_no] = trip
    per_km_by_type = {name: values["per_km"]
                      for name, values in settings()["cabs"].items()}
    for vehicle, trip in last_by_vehicle.items():
        if trip.direction != "DROP":
            continue
        point = _last_stop_point(session, trip, policy)
        if point is None:
            continue
        extra = road_km(point, home)
        per_km = per_km_by_type.get(trip.cab_type, 0)
        trip.empty_km = round(trip.empty_km + extra, 2)
        trip.cost = round(trip.cost + extra * per_km, 2)
        added += extra
    return round(added, 2)
