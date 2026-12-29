"""Re-plan only what a disruption touches, as a new version of the day's plan."""
import json
from datetime import datetime, timedelta

from sqlalchemy import select

from backend.db.models import (AuditLog, Availability, Disruption, PlanRun,
                               RosterAssignment, RunKpi, Trip, TripRider, Unassigned)
from backend.db.session import SessionLocal, engine
from backend.domain import clock, fleet
from backend.domain.context import day_demand, load_policy, office, policy_snapshot
from backend.domain.kpi import TripPlan, measure, summarise_run
from backend.domain.policy import PICKUP
from backend.geo import provider
from backend.geo.distance import drive_min, road_km
from backend.optimiser.costing import add_return_legs
from backend.optimiser.feasibility import Leg, escort_leg, fits
from backend.optimiser.router import CabType, solve_wave
from backend.safety.checker import check_run, publish, source_fingerprint
from backend.settings import settings

KINDS = ("SYNC", "ABSENT", "CAB_BREAKDOWN", "ESCORT_UNAVAILABLE",
         "CAB_RESTORED", "ESCORT_RESTORED")


def ensure_table():
    Disruption.__table__.create(engine, checkfirst=True)


def published_run(session, day):
    return session.scalars(select(PlanRun).where(
        PlanRun.service_date == day, PlanRun.published_key.is_not(None))).first()


def is_free(intervals, start, end) -> bool:
    gap = timedelta(minutes=settings()["travel"]["turnaround_min"])
    return all(end + gap <= s or e + gap <= start for s, e in intervals)


def leg_for(direction, start, end, points) -> Leg:
    if direction == PICKUP:
        return Leg(start, end, points[0], office())
    return Leg(start, end, office(), points[-1])


def stop_times(points, direction, wave_at, start, end, office_point) -> list:
    stop = settings()["travel"]["stop_min"]
    if direction == PICKUP:
        path = points + [office_point]
    else:
        path = [office_point] + points
    legs = [drive_min(road_km(a, b), wave_at) for a, b in zip(path, path[1:])]
    count = len(points)
    if direction == PICKUP:
        return [end - timedelta(minutes=sum(legs[i:]) + stop * (count - 1 - i))
                for i in range(count)]
    return [start + timedelta(minutes=sum(legs[:i + 1]) + stop * i)
            for i in range(count)]


def _members(session, trip_id):
    return session.scalars(select(TripRider).where(TripRider.trip_id == trip_id)
                           .order_by(TripRider.seq)).all()


def _view(session, run_id) -> dict:
    rows = session.execute(
        select(Trip, TripRider).join(TripRider, TripRider.trip_id == Trip.id)
        .where(Trip.run_id == run_id))
    return {f"{t.direction} {r.token}":
            f"{t.vehicle_no} {r.planned_at:%H:%M}" + (" +escort" if t.escorted else "")
            for t, r in rows}


def _excluded(session, day, kind) -> set:
    pair = {
        "CAB_BREAKDOWN": {"CAB_BREAKDOWN", "CAB_RESTORED"},
        "ESCORT_UNAVAILABLE": {"ESCORT_UNAVAILABLE", "ESCORT_RESTORED"},
    }.get(kind, {kind})
    latest = {}
    events = session.scalars(select(Disruption).where(
        Disruption.service_date == day,
        Disruption.kind.in_(pair)).order_by(Disruption.created_at, Disruption.id))
    for event in events:
        latest[event.ref] = event.kind
    outage_kind = {"CAB_BREAKDOWN": "CAB_BREAKDOWN",
                   "ESCORT_UNAVAILABLE": "ESCORT_UNAVAILABLE"}.get(kind)
    if outage_kind:
        return {ref for ref, event_kind in latest.items() if event_kind == outage_kind}
    return set(latest)


def fleet_ids(session) -> set:
    """Every vehicle number in the fleet tables (active and not)."""
    return fleet.all_vehicle_ids(session)


def escort_ids_all(session) -> list:
    """Every escort ID in the fleet tables, active and not."""
    return fleet.escort_ids(session, active_only=False)


def validate_ref(session, day, kind, ref):
    if kind in {"CAB_BREAKDOWN", "CAB_RESTORED"} and ref not in fleet_ids(session):
        raise ValueError(f"Unknown cab {ref}")
    if kind in {"ESCORT_UNAVAILABLE", "ESCORT_RESTORED"} and ref not in escort_ids_all(session):
        raise ValueError(f"Unknown escort {ref}")
    if kind == "ABSENT" and session.get(RosterAssignment, (ref, day)) is None:
        raise ValueError(f"{ref} is not rostered on {day}")


def unavailable(session, day) -> tuple[set, set]:
    """(broken cab numbers, unavailable escort ids) recorded for the date."""
    ensure_table()
    return _excluded(session, day, "CAB_BREAKDOWN"), _excluded(session, day, "ESCORT_UNAVAILABLE")


def _mark_absent(session, token, day):
    row = session.scalars(select(Availability).where(
        Availability.token == token, Availability.service_date == day)).first()
    if row is None:
        row = Availability(token=token, service_date=day)
        session.add(row)
    row.status, row.status_source = "ON_LEAVE", "SYSTEM"
    row.need_pickup, row.need_drop = False, False


def _copy_trip(session, trip, members, run_id):
    values = {c.name: getattr(trip, c.name)
              for c in Trip.__table__.columns if c.name != "id"}
    values.update(run_id=run_id, published=False)
    copy = Trip(**values)
    session.add(copy)
    session.flush()
    for m in members:
        session.add(TripRider(trip_id=copy.id, token=m.token, run_id=run_id,
                              direction=m.direction, seq=m.seq, planned_at=m.planned_at))


def _place(session, run_id, route, direction, wave_at, group, busy, policy, now):
    """Saves one route if a cab (and escort) are free. Returns a failure reason."""
    by_token = {r.token: r for r in group}
    ordered = [by_token[t] for t in route.tokens]
    preferred = getattr(route.cab_type, "name", route.cab_type)
    needed = len(ordered) + int(route.escorted)
    cabs_config = fleet.cabs_config()
    names = sorted((n for n, c in cabs_config.items() if c["seats"] >= needed),
                   key=lambda n: (n != preferred, cabs_config[n]["seats"]))
    reason = "NO_CAB"
    points = [(r.lat, r.lng) for r in ordered]
    for name in names:
        m = measure(TripPlan(direction, wave_at, ordered, name, route.escorted), policy)
        if m["start"] <= now:
            return "TOO_LATE"
        leg = leg_for(direction, m["start"], m["end"], points)
        vehicle = next((v for v in fleet.vehicles_by_type(session).get(name, [])
                        if v not in busy["broken"]
                        and fits(busy["cabs"].get(v, []), leg)), None)
        if vehicle is None:
            continue
        escort = None
        if route.escorted:
            escort = next((e for e in busy["escort_ids"]
                           if fits(busy["escorts"].get(e, []),
                                   escort_leg(leg, office()))), None)
            if escort is None:
                return "DISPATCH_BLOCKED_NO_ESCORT"

        empty = road_km(office(), points[0] if direction == PICKUP else points[-1])
        trip = Trip(run_id=run_id, direction=direction, cab_type=name,
                    vehicle_no=vehicle, escorted=route.escorted, escort_no=escort,
                    planned_start=m["start"], planned_end=m["end"],
                    loaded_km=round(m["km"] - empty, 2), empty_km=round(empty, 2),
                    cost=round(m["cost"], 2), published=False)
        session.add(trip)
        session.flush()
        times = stop_times(points, direction, wave_at, m["start"], m["end"], office())
        for seq, (rider, when) in enumerate(zip(ordered, times), start=1):
            session.add(TripRider(trip_id=trip.id, token=rider.token, run_id=run_id,
                                  direction=direction, seq=seq, planned_at=when))
        busy["cabs"].setdefault(vehicle, []).append(leg)
        if escort:
            busy["escorts"].setdefault(escort, []).append(escort_leg(leg, office()))
        return None
    return reason


def propose(day, kind: str, ref: str, actor: str, now: datetime | None = None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"Unknown event {kind}")
    if kind != "SYNC" and not ref:
        raise ValueError("This event needs a reference (employee, cab or escort)")
    ensure_table()
    now = now or clock.now()
    policy = load_policy()
    cfg = settings()

    with SessionLocal() as session, fleet.fleet_snapshot(session) as effective_fleet:
        base = published_run(session, day)
        if base is None:
            raise ValueError("No published plan for this date")
        validate_ref(session, day, kind, ref)
        if kind == "ABSENT":
            _mark_absent(session, ref, day)
        event = Disruption(service_date=day, kind=kind, ref=ref,
                           base_run_id=base.id, created_by=actor)
        session.add(event)
        session.flush()

        riders, wave_of = day_demand(session, day, policy)
        escort_ids = list(effective_fleet["escorts"])
        gone = _excluded(session, day, "ESCORT_UNAVAILABLE")
        busy = {"cabs": {}, "escorts": {},
                "broken": _excluded(session, day, "CAB_BREAKDOWN"),
                "escort_ids": [e for e in escort_ids if e not in gone]}

        keep, pool, handled, held, starts = [], {}, set(), [], []
        for trip in session.scalars(select(Trip).where(Trip.run_id == base.id)).all():
            members = _members(session, trip.id)
            present = [m for m in members if (trip.direction, m.token) in riders]
            unusable = trip.vehicle_no in busy["broken"] or trip.escort_no in gone
            edge = trip.planned_end if trip.direction == PICKUP else trip.planned_start
            retimed = any(abs((edge - wave_of[(trip.direction, m.token)]).total_seconds()) >= 60
                          for m in present)
            affected = (unusable or retimed or len(present) != len(members) or not trip.published)
            if trip.planned_start <= now or not affected:
                keep.append((trip, members))
                handled.update((trip.direction, m.token) for m in members)
                continue
            starts.append(trip.planned_start)
            keys = [(trip.direction, m.token) for m in present]
            handled.update(keys)
            for key in keys:
                pool.setdefault((key[0], wave_of[key]), []).append(riders[key])
            unsafe = False
            if keys:
                left = TripPlan(trip.direction, wave_of[keys[0]],
                                [riders[k] for k in keys],
                                trip.cab_type, bool(trip.escorted))
                unsafe = measure(left, policy)["violations"] > 0
            if trip.published and (unusable or unsafe or retimed):
                trip.published = False
                trip.safety_verdict = "DISPATCH_BLOCKED"
                held.append(trip.vehicle_no)

        for key, rider in riders.items():
            if key not in handled:
                pool.setdefault((key[0], wave_of[key]), []).append(rider)

        run = PlanRun(service_date=day, run_type="REPAIR",
                      policy_hash=source_fingerprint(session, day, policy))
        session.add(run)
        session.flush()

        for trip, members in keep:
            _copy_trip(session, trip, members, run.id)
            points = [(riders[k].lat, riders[k].lng) for k in
                      ((trip.direction, m.token) for m in members) if k in riders]
            if not points:
                continue
            leg = leg_for(trip.direction, trip.planned_start, trip.planned_end, points)
            busy["cabs"].setdefault(trip.vehicle_no, []).append(leg)
            if trip.escort_no:
                busy["escorts"].setdefault(trip.escort_no, []).append(escort_leg(leg, office()))

        cab_types = [CabType(name, values["seats"],
                             sum(v not in busy["broken"]
                                 for v in effective_fleet["vehicles"].get(name, [])),
                             values["per_trip"], values["per_km"])
                     for name, values in effective_fleet["types"].items()]
        unplaced = []
        for (direction, wave_at), group in sorted(pool.items()):
            routes, failed = solve_wave(group, direction, wave_at, office(), cab_types,
                                        len(busy["escort_ids"]),
                                        policy.ride_cap(wave_at), policy)
            failed = dict(failed)
            for route in routes:
                reason = _place(session, run.id, route, direction, wave_at,
                                group, busy, policy, now)
                if reason:
                    failed.update({t: reason for t in route.tokens})
                else:
                    starts.append(wave_at)
            for token, reason in failed.items():
                session.add(Unassigned(run_id=run.id, token=token,
                                       direction=direction, reason=reason))
                unplaced.append(f"{direction} {token}: {reason}")

        session.flush()
        add_return_legs(session, run.id, policy)
        run.distance_source = "+".join(provider.used_distance_sources()) or "estimate"
        session.add(run)
        with policy_snapshot(policy):
            verdicts = check_run(session, run.id)
        kpis = summarise_run(session, run.id, policy)
        if kpis is not None:
            session.merge(RunKpi(run_id=run.id, kpis=json.dumps(kpis)))
        before, after = _view(session, base.id), _view(session, run.id)
        changes = {k: {"before": before.get(k), "after": after.get(k)}
                   for k in sorted(before.keys() | after.keys())
                   if before.get(k) != after.get(k)}
        urgent_window = timedelta(minutes=cfg["repair"]["urgent_window_min"])
        urgent = bool(starts) and min(starts) - now <= urgent_window
        summary = {
            "changes": changes,
            "unchanged": len(after.keys() - changes.keys()),
            "held_now": held,
            "unplaced": unplaced,
            "blocked_trips": sum(v == "DISPATCH_BLOCKED" for v in verdicts.values()),
            "urgent": urgent,
            "demand": sorted(f"{d} {t}" for d, t in riders),
        }
        event.repair_run_id = run.id
        event.summary = json.dumps(summary)
        session.add(AuditLog(actor=actor, action="REPAIR_PROPOSED",
                             detail=f"{day} {kind} {ref} run {run.id}"))
        session.commit()
        event_id, run_id, base_id = event.id, run.id, base.id

    applied = False
    if urgent and cfg["repair"].get("auto_apply_urgent", True):
        apply(event_id, f"{actor} (urgent)")
        applied = True
    from backend.api.alerts import raise_blocked_alerts, resolve_cleared_alerts

    if applied:
        raise_blocked_alerts(run_id)
        resolve_cleared_alerts(run_id)
    else:
        raise_blocked_alerts(base_id)
        raise_blocked_alerts(run_id)
    summary.pop("demand")
    return {"disruption_id": event_id, "run_id": run_id, "applied": applied, **summary}


def apply(disruption_id: int, actor: str) -> dict:
    ensure_table()
    policy = load_policy()
    with SessionLocal() as session:
        event = session.get(Disruption, disruption_id)
        if event is None or event.applied:
            raise ValueError("No pending proposal with that number")
        base = published_run(session, event.service_date)
        if base is None or base.id != event.base_run_id:
            raise ValueError("The plan changed since this proposal. Propose again.")
        riders, _ = day_demand(session, event.service_date, policy)
        if sorted(f"{d} {t}" for d, t in riders) != json.loads(event.summary)["demand"]:
            raise ValueError("Rider statuses changed. Propose again.")
        run_id = event.repair_run_id

    with policy_snapshot(policy), SessionLocal() as session:
        result = publish(session, run_id, actor)
    with SessionLocal() as session:
        session.get(Disruption, disruption_id).applied = True
        session.commit()
    return result