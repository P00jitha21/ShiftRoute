"""Runs the real planner on a throw-away in-memory copy of the data."""
from sqlalchemy import create_engine, insert, select
from sqlalchemy.orm import Session

from backend.db.models import (Availability, Base, Employee, PiiVault,
                               RosterAssignment, Trip, TripRider, Unassigned)
from backend.domain.context import day_demand, policy_snapshot
from backend.domain.kpi import TripPlan, summarise
from backend.optimiser.planner import plan_day
from backend.safety.checker import check_run

TABLES = [Employee.__table__, PiiVault.__table__,
          Availability.__table__, RosterAssignment.__table__]


def snapshot(session) -> dict:
    return {t.name: [dict(r) for r in session.execute(select(t)).mappings()]
            for t in TABLES}


def evaluate(data: dict, day, policy, changes: dict | None = None):
    """changes: {token: new shift code}. Returns (kpis, trips, unplaced tokens)."""
    changes = changes or {}
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine, expire_on_commit=False) as scratch:
            for table in TABLES:
                rows = [dict(r) for r in data[table.name]]
                if table.name == RosterAssignment.__table__.name:
                    for row in rows:
                        if row["service_date"] == day and row["token"] in changes:
                            row["shift_code"] = changes[row["token"]]
                if rows:
                    scratch.execute(insert(table), rows)
            scratch.commit()

            with policy_snapshot(policy):
                run = plan_day(scratch, day, policy=policy)
                scratch.flush()
                check_run(scratch, run.id)
            scratch.commit()

            riders, wave_of = day_demand(scratch, day, policy)
            trips = []
            for trip in scratch.scalars(select(Trip).where(Trip.run_id == run.id)):
                members = scratch.scalars(
                    select(TripRider).where(TripRider.trip_id == trip.id)
                    .order_by(TripRider.seq)).all()
                keys = [(trip.direction, m.token) for m in members]
                trip_rides = [
                    ((trip.planned_end - member.planned_at).total_seconds() / 60)
                    if trip.direction == "PICKUP"
                    else ((member.planned_at - trip.planned_start).total_seconds() / 60)
                    for member in members
                ]
                trips.append(TripPlan(
                    trip.direction, wave_of[keys[0]], [riders[k] for k in keys],
                    trip.cab_type, bool(trip.escorted),
                    saved_km=trip.loaded_km + trip.empty_km,
                    saved_cost=trip.cost,
                    saved_ride_min=max(trip_rides, default=0),
                    saved_start=trip.planned_start,
                    saved_end=trip.planned_end))
            blocked = sum(t.safety_verdict == "DISPATCH_BLOCKED" for t in scratch.scalars(
                select(Trip).where(Trip.run_id == run.id)))
            unplaced = [u.token for u in scratch.scalars(
                select(Unassigned).where(Unassigned.run_id == run.id))]
    finally:
        engine.dispose()
    kpis = summarise(trips, policy, len(unplaced))
    kpis["compliance_violations"] += blocked
    return {**kpis, "blocked_trips": blocked}, trips, unplaced