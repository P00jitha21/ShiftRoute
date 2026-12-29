from datetime import date, timedelta

from sqlalchemy.orm import Session

from backend.db.models import PlanRun, Trip, TripRider, Unassigned
from backend.domain import fleet
from backend.domain.context import load_policy
from backend.domain.eligibility import demand_for
from backend.domain.policy import DROP, PICKUP, Policy
from backend.geo import provider
from backend.geo.distance import drive_min, road_km
from backend.optimiser.costing import add_return_legs
from backend.optimiser.router import CabType, solve_wave
from backend.optimiser.waves import build_waves
from backend.safety.checker import source_fingerprint
from backend.settings import settings


def plan_day(session: Session, service_date: date,
             broken: frozenset = frozenset(), no_escorts: frozenset = frozenset(),
             policy: Policy | None = None) -> PlanRun:
    cfg, policy = settings(), policy or load_policy()
    office = (cfg["site"]["lat"], cfg["site"]["lng"])
    with fleet.fleet_snapshot(session) as effective_fleet:
        cab_types = [CabType(name, values["seats"], sum(
            vehicle not in broken for vehicle in effective_fleet["vehicles"].get(name, [])),
            values["per_trip"], values["per_km"])
            for name, values in effective_fleet["types"].items()]
        escorts_available = [e for e in effective_fleet["escorts"]
                              if e not in no_escorts]
        run = PlanRun(service_date=service_date, run_type="CABS_ONLY",
                      policy_hash=source_fingerprint(session, service_date, policy))
        session.add(run)
        session.flush()

        drafts = []
        for direction in (PICKUP, DROP):
            riders, _ = demand_for(session, service_date, direction, policy)
            points = {r.token: (r.lat, r.lng) for r in riders}
            codes = {r.shift_code for r in riders}
            for wave_at, wave_codes in build_waves(codes, direction, service_date, policy):
                wave = [r for r in riders if r.shift_code in wave_codes]
                routes, unplaced = solve_wave(
                    wave, direction, wave_at, office, cab_types,
                    len(escorts_available), policy.ride_cap(wave_at),
                    policy)
                for token, reason in unplaced.items():
                    session.add(Unassigned(run_id=run.id, token=token,
                                           direction=direction, reason=reason))
                for route in routes:
                    if direction == PICKUP:
                        times = [wave_at - timedelta(minutes=m) for m in route.ride_min]
                        start, end = times[0], wave_at
                        first, last = points[route.tokens[0]], office
                    else:
                        times = [wave_at + timedelta(minutes=m) for m in route.ride_min]
                        start, end = wave_at, times[-1]
                        first, last = office, points[route.tokens[-1]]
                    drafts.append((start, end, direction, route, times, first, last))

        _assign_and_save(session, run, drafts, office, cfg, effective_fleet,
                         broken, no_escorts)
        # Which distance source actually produced this plan (gap 4).
        run.distance_source = "+".join(provider.used_distance_sources()) or "estimate"
    add_return_legs(session, run.id, policy)
    return run


def _assign_and_save(session, run, drafts, office, cfg, effective_fleet,
                     broken, no_escorts) -> None:
    buffer = timedelta(minutes=cfg["travel"]["turnaround_min"])
    cabs = [{"id": vehicle, "type": name, "free": None, "at": office}
            for name, ids in effective_fleet["vehicles"].items()
            for vehicle in ids if vehicle not in broken]
    escorts = [{"id": escort_id, "free": None}
               for escort_id in effective_fleet["escorts"]
               if escort_id not in no_escorts]

    def drive(a, b, at):
        return timedelta(minutes=drive_min(road_km(a, b), at))

    for start, end, direction, route, times, first, last in sorted(drafts, key=lambda d: d[0]):
        free = [c for c in cabs if c["type"] == route.cab_type and
                (c["free"] is None or c["free"] + buffer + drive(c["at"], first, start) <= start)]
        cab = min(free, key=lambda c: (c["free"] is None, road_km(c["at"], first)), default=None)
        empty_km = road_km(cab["at"], first) if cab else 0.0
        per_km = effective_fleet["types"][route.cab_type]["per_km"]

        escort = None
        if route.escorted:
            # Escorts leave from the office and return to it
            busy_from = start - drive(office, first, start)
            escort = next((e for e in escorts
                           if e["free"] is None or e["free"] <= busy_from), None)
            if escort:
                escort["free"] = end + drive(last, office, end)
        if cab:
            cab["free"], cab["at"] = end, last

        trip = Trip(run_id=run.id, direction=direction, cab_type=route.cab_type,
                    vehicle_no=cab["id"] if cab else None,
                    escorted=route.escorted, escort_no=escort["id"] if escort else None,
                    planned_start=start, planned_end=end,
                    loaded_km=round(route.km, 2), empty_km=round(empty_km, 2),
                    cost=round(route.cost + empty_km * per_km, 2))
        session.add(trip)
        session.flush()
        for seq, (token, at) in enumerate(zip(route.tokens, times), start=1):
            session.add(TripRider(trip_id=trip.id, token=token, run_id=run.id,
                                  direction=direction, seq=seq, planned_at=at))
