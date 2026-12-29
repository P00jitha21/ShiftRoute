import hashlib
import json
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.db.models import (AuditLog, Availability, Disruption, Employee,
                               Holiday, PiiVault, PlanRun, RosterAssignment,
                               SafetyCheck, Trip, TripRider, Unassigned)
from backend.domain import fleet
from backend.domain import clock
from backend.domain.context import load_policy, office
from backend.domain.policy import PICKUP, Policy
from backend.ingest.loader import decrypt
from backend.optimiser.feasibility import Leg, escort_leg, fits
from backend.settings import settings


def source_fingerprint(session: Session, day, policy: Policy | None = None,
                       lock: bool = False) -> str:
    """Hash every mutable planning input used to build a day's draft."""
    policy = policy or load_policy()
    roster_query = select(RosterAssignment).where(
        RosterAssignment.service_date == day).order_by(RosterAssignment.token)
    availability_query = select(Availability).where(
        Availability.service_date == day).order_by(Availability.token)
    outage_query = select(Disruption).where(
        Disruption.service_date == day,
        Disruption.kind.in_({
            "CAB_BREAKDOWN", "CAB_RESTORED",
            "ESCORT_UNAVAILABLE", "ESCORT_RESTORED",
        })).order_by(Disruption.id)
    if lock:
        roster_query = roster_query.with_for_update()
        availability_query = availability_query.with_for_update()
        outage_query = outage_query.with_for_update()
    roster = [(row.token, row.shift_code) for row in session.scalars(roster_query)]
    availability = [(row.token, row.status, row.need_pickup, row.need_drop)
                    for row in session.scalars(availability_query)]
    outages = [(row.kind, row.ref, row.id)
               for row in session.scalars(outage_query)]
    holidays = [(row.site, row.team, str(row.service_date))
                for row in session.scalars(select(Holiday).where(
                    Holiday.service_date == day))]
    effective_fleet = fleet.fleet_config(session)
    config = settings()
    snapshot = {
        "roster": roster,
        "availability": availability,
        "policy": policy.fingerprint(),
        "settings": config,
        "outages": outages,
        "holidays": holidays,
        # Fleet rows from the database, so a fleet change forces a re-plan.
        "fleet": effective_fleet,
    }
    encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()[:16]


def _leg(session: Session, trip: Trip, policy: Policy) -> Leg | None:
    """Where and when a trip starts and ends, or None if that cannot be known."""
    day = session.get(PlanRun, trip.run_id).service_date
    points = []
    for rider in session.scalars(select(TripRider).where(TripRider.trip_id == trip.id)
                                 .order_by(TripRider.seq)):
        assignment = session.get(RosterAssignment, (rider.token, day))
        vault = session.get(PiiVault, rider.token)
        if assignment is None or vault is None:
            continue
        doorstep = policy.is_doorstep(assignment.shift_code, trip.direction)
        points.append(tuple(decrypt(vault.home_enc if doorstep else vault.pickup_enc)))
    if not points:
        return None
    ends = (points[0], office()) if trip.direction == PICKUP else (office(), points[-1])
    return Leg(trip.planned_start, trip.planned_end, *ends)


def _clashes(trip: Trip, others: list[Trip], legs: dict) -> list[str]:
    bad = []
    for field in ("vehicle_no", "escort_no"):
        mine = getattr(trip, field)
        for other in others:
            if mine is None or other.id == trip.id or getattr(other, field) != mine:
                continue
            a, b = legs[trip.id], legs[other.id]
            if a is None or b is None:
                clash = (other.planned_start < trip.planned_end
                         and trip.planned_start < other.planned_end)
            elif field == "vehicle_no":
                clash = not fits([b], a)
            else:
                a, b = escort_leg(a, office()), escort_leg(b, office())
                clash = a.start < b.end and b.start < a.end
            if clash:
                bad.append(f"{field} cannot serve this and trip {other.id}")
    return bad


def _check_trip(session: Session, trip: Trip, run: PlanRun,
                policy: Policy, others: list[Trip],
                legs: dict, cab_types: dict[str, set[str]],
                escort_ids: set[str], unavailable_cabs: set[str],
                unavailable_escorts: set[str], now: datetime,
                reject_started: bool) -> dict[str, tuple[bool, str]]:
    riders = session.execute(
        select(TripRider, Employee)
        .join(Employee, Employee.token == TripRider.token)
        .where(TripRider.trip_id == trip.id).order_by(TripRider.seq)).all()
    pickup = trip.direction == PICKUP
    results: dict[str, tuple[bool, str]] = {}

    if run.status == "PUBLISHED":
        from backend.domain.context import day_demand
        travelling, _ = day_demand(session, run.service_date, policy)
        riders = [(m, e) for m, e in riders if (trip.direction, m.token) in travelling]
    protected = [policy.is_protected(e.gender) for _, e in riders]

    def record(key: str, bad: list[str]) -> None:
        results[key] = (not bad, "; ".join(bad)[:300])

    cab_config = fleet.cabs_config().get(trip.cab_type)
    seats = cab_config["seats"] if cab_config else 0
    record("seats", [] if riders and len(riders) + trip.escorted <= seats
           else ["empty or over capacity"])

    edge_bad = []
    if riders and not trip.escorted and policy.value("no_first_or_last"):
        if protected[0 if pickup else -1]:
            edge_bad = ["woman first picked up or last dropped without escort"]
    record("no_first_or_last", edge_bad)

    order_bad = []
    if not pickup and policy.value("women_before_men"):
        seen_man = False
        for flag in protected:
            if flag and seen_man:
                order_bad = ["a woman gets down after a man"]
            seen_man = seen_man or not flag
    record("women_before_men", order_bad)

    ride_bad, timing_bad, eligible_bad, consent_bad = [], [], [], []
    for rider, emp in riders:
        assignment = session.get(RosterAssignment, (emp.token, run.service_date))
        avail = session.get(Availability, (emp.token, run.service_date))
        if assignment is None:
            eligible_bad.append(f"{emp.token} not rostered")
            continue
        code = assignment.shift_code
        start, end = policy.shift_times(code, run.service_date)
        ride = (trip.planned_end - rider.planned_at) if pickup \
            else (rider.planned_at - trip.planned_start)
        # The ride-time cap depends on the wave's peak window (clause 2.3.4).
        wave_at = trip.planned_end if pickup else trip.planned_start
        if ride > timedelta(minutes=policy.ride_cap(wave_at) + 0.1):
            ride_bad.append(f"{emp.token} rides too long")
        if pickup:
            early = (start - trip.planned_end).total_seconds() / 60
            if not policy.value("arrive_early_min") <= early <= policy.value("arrive_early_max"):
                timing_bad.append(f"{emp.token} arrives {early:.0f} min early")
        else:
            wait = (trip.planned_start - end).total_seconds() / 60
            if not policy.value("drop_buffer_min") <= wait <= policy.value("drop_wait_max"):
                timing_bad.append(f"{emp.token} departs {wait:.0f} min after shift")
        needed = avail is None or (
            avail.status == "OFFICE" and (avail.need_pickup if pickup else avail.need_drop))
        grade_ok = emp.grade in policy.value("eligible_grades") or emp.grade_exception
        if not (needed and grade_ok and emp.opt_in and emp.declaration_signed
                and emp.served_area and emp.transport_status == "ACTIVE"
                and getattr(emp, "active", True) is not False
                and policy.cab_allowed(code, trip.direction)):
            eligible_bad.append(f"{emp.token} not entitled to this trip")
        if policy.is_protected(emp.gender) and policy.needs_consent(code) \
                and not emp.night_consent:
            consent_bad.append(f"{emp.token} has no night consent")
    record("ride_time", ride_bad)
    record("shift_timing", timing_bad)
    record("eligibility", eligible_bad)
    record("night_consent", consent_bad)

    vehicle_bad = []
    if not trip.vehicle_no:
        vehicle_bad.append("no free cab")
    elif trip.vehicle_no not in cab_types.get(trip.cab_type, set()):
        vehicle_bad.append("unknown cab or cab type mismatch")
    elif trip.planned_start > clock.now() and trip.vehicle_no in unavailable_cabs:
        vehicle_bad.append("cab is unavailable")
    record("vehicle_assigned", vehicle_bad)

    escort_bad = []
    if trip.escorted:
        if not trip.escort_no:
            escort_bad.append("no free escort")
        elif trip.escort_no not in escort_ids:
            escort_bad.append("unknown escort")
        elif trip.planned_start > clock.now() and trip.escort_no in unavailable_escorts:
            escort_bad.append("escort is unavailable")
    record("escort_assigned", escort_bad)
    record("double_booking", _clashes(trip, others, legs))
    record("not_started", ["trip has already started"]
           if reject_started and trip.planned_start <= now else [])
    return results


def check_run(session: Session, run_id: int) -> dict[int, str]:
    run, policy = session.get(PlanRun, run_id), load_policy()
    if run is None:
        raise ValueError(f"No plan run {run_id}")
    now = clock.now()
    reject_started = run.status != "PUBLISHED" and run.run_type != "REPAIR"
    trips = list(session.scalars(select(Trip).where(Trip.run_id == run_id)))
    other_live = list(session.scalars(select(Trip).join(PlanRun, PlanRun.id == Trip.run_id)
                      .where(Trip.published, PlanRun.service_date != run.service_date)))
    legs = {t.id: _leg(session, t, policy) for t in trips + other_live}
    config = settings()
    effective_fleet = fleet.fleet_config(session)
    cab_types = {name: set(ids) for name, ids in effective_fleet["vehicles"].items()}
    escort_ids = set(effective_fleet["escorts"])
    latest_outages = {}
    for outage in session.scalars(select(Disruption).where(
            Disruption.service_date == run.service_date,
            Disruption.kind.in_({
                "CAB_BREAKDOWN", "CAB_RESTORED",
                "ESCORT_UNAVAILABLE", "ESCORT_RESTORED",
            })).order_by(Disruption.created_at, Disruption.id)):
        resource = "CAB" if outage.kind.startswith("CAB_") else "ESCORT"
        latest_outages[(resource, outage.ref)] = outage.kind
    unavailable_cabs = {
        ref for (resource, ref), kind in latest_outages.items()
        if resource == "CAB" and kind == "CAB_BREAKDOWN"
    }
    unavailable_escorts = {
        ref for (resource, ref), kind in latest_outages.items()
        if resource == "ESCORT" and kind == "ESCORT_UNAVAILABLE"
    }
    verdicts = {}
    for trip in trips:
        results = _check_trip(session, trip, run, policy, trips + other_live, legs,
                              cab_types, escort_ids, unavailable_cabs,
                              unavailable_escorts, now, reject_started)
        session.execute(delete(SafetyCheck).where(SafetyCheck.trip_id == trip.id))
        for key, (passed, detail) in results.items():
            session.add(SafetyCheck(trip_id=trip.id, rule_key=key,
                                    passed=passed, detail=detail))
        if not all(passed for passed, _ in results.values()):
            trip.safety_verdict = "DISPATCH_BLOCKED"
            trip.published = False
        else:
            trip.safety_verdict = "PASS_WITH_ESCORT" if trip.escorted else "PASS"
        verdicts[trip.id] = trip.safety_verdict

    from backend.domain.context import day_demand

    demand, _ = day_demand(session, run.service_date, policy)
    placed = set(session.execute(
        select(TripRider.direction, TripRider.token)
        .join(Trip, Trip.id == TripRider.trip_id)
        .where(Trip.run_id == run_id)).all())
    placed.update(session.execute(
        select(Unassigned.direction, Unassigned.token)
        .where(Unassigned.run_id == run_id)).all())
    missing = set(demand) - placed
    for direction, token in missing:
        session.add(Unassigned(run_id=run_id, token=token,
                               direction=direction, reason="NOT_COVERED"))
    return verdicts


def publish(session: Session, run_id: int, actor: str) -> dict[str, int]:
    """One transaction. Passing trips go live; blocked ones are held for the night desk."""
    with session.begin():
        run = session.scalar(select(PlanRun).where(PlanRun.id == run_id).with_for_update())
        if run is None or run.status != "DRAFT":
            raise ValueError("only an existing draft run can be published")
        current_fingerprint = source_fingerprint(
            session, run.service_date, load_policy(), lock=True)
        if run.policy_hash != current_fingerprint:
            raise ValueError("Planning inputs changed since this plan was created. Re-plan before publishing.")
        verdicts = check_run(session, run_id)
        key = f"{settings()['site']['code']}|{run.service_date}"
        old = session.scalar(
            select(PlanRun).where(PlanRun.published_key == key).with_for_update())
        if old:
            old.status, old.published_key = "SUPERSEDED", None
            for trip in session.scalars(select(Trip).where(Trip.run_id == old.id)):
                trip.published = False
            session.flush()
        run.status, run.published_key = "PUBLISHED", key
        live = 0
        for trip in session.scalars(select(Trip).where(Trip.run_id == run_id)):
            trip.published = verdicts[trip.id] != "DISPATCH_BLOCKED"
            live += trip.published
        held = len(verdicts) - live
        session.add(AuditLog(actor=actor, action="PUBLISH",
                             detail=f"run={run_id} live={live} held={held}"))
    return {"live": live, "held": held}