"""Small endpoints needed by the web screens."""
import json
from datetime import date

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

from backend.api.security import require
from backend.db.models import (Availability, PlanRun, RunKpi, RosterAssignment,
                               Trip, TripRider, Unassigned)
from backend.db.session import SessionLocal
from backend.domain import clock, fleet
from backend.domain.kpi import summarise_run
from backend.settings import settings

router = APIRouter(tags=["web"])


@router.get("/web/config")
def web_config():
    with SessionLocal() as session:
        escorts = fleet.escort_ids(session) or [
            fleet.format_escort_id(number)
            for number in range(1, int(settings()["escorts"]["count"]) + 1)]
    agent = settings().get("agent", {})
    return {"today": clock.today(), "escorts": escorts,
            "job_poll_seconds": agent.get("job_poll_seconds", 1),
            "job_max_polls": agent.get("job_max_polls", 180)}


@router.get("/web/schedule")
def schedule(_user=Depends(require("admin", "night_desk"))):
    today = date.fromisoformat(clock.today())
    with SessionLocal() as session:
        roster_counts = dict(session.execute(
            select(RosterAssignment.service_date, func.count())
            .group_by(RosterAssignment.service_date)).all())
        availability_counts = dict(session.execute(
            select(Availability.service_date, func.count())
            .group_by(Availability.service_date)).all())
        runs = session.scalars(select(PlanRun).order_by(
            PlanRun.service_date.desc(), PlanRun.id.desc())).all()
        trip_counts = {
            run_id: (trip_count, cab_count)
            for run_id, trip_count, cab_count in session.execute(
                select(Trip.run_id, func.count(Trip.id),
                       func.count(func.distinct(Trip.vehicle_no)))
                .group_by(Trip.run_id)).all()
        }

    days = {today}
    days.update(roster_counts)
    days.update(availability_counts)
    plans_by_day = {}
    for run in runs:
        days.add(run.service_date)
        trips, cabs = trip_counts.get(run.id, (0, 0))
        plans_by_day.setdefault(run.service_date, []).append({
            "id": run.id, "type": run.run_type, "status": run.status,
            "trips": trips, "cabs": cabs,
        })

    return {
        "today": today,
        "days": [{
            "service_date": service_date,
            "period": ("past" if service_date < today else
                       "future" if service_date > today else "today"),
            "rostered": roster_counts.get(service_date, 0),
            "availability": availability_counts.get(service_date, 0),
            "plans": plans_by_day.get(service_date, []),
        } for service_date in sorted(days, reverse=True)],
    }


@router.get("/plans")
def list_plans(service_date: date | None = None,
               _user=Depends(require("admin", "night_desk"))):
    """Return plans for one date, or all service dates when no date is supplied."""
    with SessionLocal() as session:
        query = select(PlanRun).order_by(
            PlanRun.service_date.desc(), PlanRun.id.desc())
        if service_date is not None:
            query = query.where(PlanRun.service_date == service_date)
        runs = session.scalars(query).all()
    return [{"id": r.id, "service_date": str(r.service_date),
             "type": r.run_type, "status": r.status,
             "distance_source": r.distance_source} for r in runs]


@router.get("/ops/roster-dates")
def roster_dates(_user=Depends(require("admin", "night_desk"))):
    with SessionLocal() as session:
        rows = session.execute(
            select(RosterAssignment.service_date,
                   func.count(RosterAssignment.token))
            .group_by(RosterAssignment.service_date)
            .order_by(RosterAssignment.service_date.desc())).all()
        planned = {}
        runs = session.scalars(select(PlanRun).where(
            PlanRun.published_key.is_not(None))).all()
        for run in runs:
            vehicles = session.execute(
                select(func.count(func.distinct(Trip.vehicle_no)),
                       func.count(Trip.id),
                       func.coalesce(func.sum(Trip.cost), 0))
                .where(Trip.run_id == run.id, Trip.published.is_(True))).one()
            planned[str(run.service_date)] = {
                "vehicles": int(vehicles[0]),
                "trips": int(vehicles[1]),
                "cost": round(float(vehicles[2]), 2),
            }
    return {
        "today": clock.today(),
        "dates": [
            {"service_date": str(service_date), "employees": count,
             **({"vehicles": planned[str(service_date)]["vehicles"],
                 "trips": planned[str(service_date)]["trips"],
                 "cost": planned[str(service_date)]["cost"]}
                if str(service_date) in planned else {})}
            for service_date, count in rows
        ],
    }


@router.get("/ops/dashboard")
def dashboard(service_date: date | None = None, _user=Depends(require("admin", "night_desk"))):
    """The night desk's live dashboard (gap 7): KPIs of the published plan,
    safety, open tickets, and the latest manual-versus-optimised comparison
    so switching tabs never loses it."""
    from backend.api.assistant import Ticket
    from backend.api.store import Job

    day = service_date or date.fromisoformat(clock.today())
    with SessionLocal() as session:
        run = session.scalars(select(PlanRun).where(
            PlanRun.service_date == day,
            PlanRun.published_key.is_not(None))).first()
        kpis = None
        held = blocked = 0
        trips_total = 0
        if run is not None:
            trips_total = session.scalar(select(func.count(Trip.id)).where(
                Trip.run_id == run.id))
            held = session.scalar(select(func.count(Trip.id)).where(
                Trip.run_id == run.id, Trip.published.is_(False)))
            blocked = session.scalar(select(func.count(Trip.id)).where(
                Trip.run_id == run.id,
                Trip.safety_verdict == "DISPATCH_BLOCKED"))
            saved = session.get(RunKpi, run.id)
            if saved is not None:
                kpis = json.loads(saved.kpis)
            else:
                kpis = summarise_run(session, run.id)
                if kpis is not None:
                    session.merge(RunKpi(run_id=run.id, kpis=json.dumps(kpis)))
                    session.commit()
        unassigned = session.scalar(select(func.count(Unassigned.id)).where(
            Unassigned.run_id == run.id)) if run is not None else 0
        from sqlalchemy import inspect
        if inspect(session.get_bind()).has_table(Ticket.__tablename__):
            open_tickets = session.scalar(select(func.count(Ticket.id)).where(
                Ticket.status == "OPEN"))
        else:
            open_tickets = 0
        compare = session.scalars(select(Job).where(
            Job.kind == "COMPARE", Job.status == "DONE",
            Job.result.is_not(None)).order_by(Job.id.desc())).first()
        latest_compare = json.loads(compare.result) if compare else None
    return {
        "service_date": str(day),
        "published": run is not None,
        "run_id": run.id if run else None,
        "distance_source": run.distance_source if run else None,
        "kpis": kpis,
        "trips": trips_total,
        "held_trips": held,
        "blocked_trips": blocked,
        "unassigned": unassigned,
        "open_tickets": open_tickets,
        "latest_compare": latest_compare,
    }


@router.get("/plans/{run_id}/summary")
def plan_summary(run_id: int, _user=Depends(require("admin", "night_desk"))):
    """Counts plus only the blocked or unassigned items (gap: plan summary
    tool) so the model does not need every trip."""
    with SessionLocal() as session:
        run = session.get(PlanRun, run_id)
        if run is None:
            from fastapi import HTTPException

            raise HTTPException(404, "No plan with that id")
        trips = session.scalars(select(Trip).where(Trip.run_id == run_id)).all()
        blocked, live = [], 0
        for trip in trips:
            riders = session.scalars(select(TripRider).where(
                TripRider.trip_id == trip.id).order_by(TripRider.seq)).all()
            if trip.safety_verdict == "DISPATCH_BLOCKED" or not trip.published:
                blocked.append({"id": trip.id, "direction": trip.direction,
                                "cab": trip.vehicle_no,
                                "verdict": trip.safety_verdict,
                                "riders": [r.token for r in riders]})
            else:
                live += 1
        unassigned = [{"code": u.token, "direction": u.direction,
                       "reason": u.reason}
                      for u in session.scalars(select(Unassigned).where(
                          Unassigned.run_id == run_id))]
        saved = session.get(RunKpi, run_id)
    return {"run_id": run_id, "service_date": str(run.service_date),
            "status": run.status, "run_type": run.run_type,
            "distance_source": run.distance_source,
            "trips": len(trips), "live_trips": live,
            "blocked_trips": blocked, "unassigned": unassigned,
            "kpis": json.loads(saved.kpis) if saved else None}


@router.get("/web/plans/{run_id}/map")
def plan_map(run_id: int, _user=Depends(require("admin", "night_desk"))):
    import h3

    from backend.db.models import Employee
    from backend.domain.context import office

    trips = {}
    with SessionLocal() as session:
        rows = session.execute(
            select(Trip, TripRider, Employee.h3_cell)
            .join(TripRider, TripRider.trip_id == Trip.id)
            .join(Employee, Employee.token == TripRider.token)
            .where(Trip.run_id == run_id).order_by(Trip.id, TripRider.seq))
        for trip, rider, cell in rows:
            item = trips.setdefault(trip.id, {
                "id": trip.id, "direction": trip.direction, "points": []})
            lat, lng = h3.cell_to_latlng(cell)
            item["points"].append({"code": rider.token, "lat": lat, "lng": lng})
    return {"office": office(), "trips": list(trips.values())}
