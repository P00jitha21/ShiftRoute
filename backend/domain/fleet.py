"""Fleet repository: vehicle types, vehicles and escorts from the database.

Cabs and escorts live in tables seeded once from settings.yaml (gap 2);
planner, repair, checker, jobs and kpi read them through this module instead
of cab_ids()/settings()["cabs"]. When the tables are empty (a scratch
database in a test, for example), the YAML configuration is used unchanged,
so a fresh database behaves exactly like the file-based fleet until an admin
manages it.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Generator

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import Escort, Vehicle, VehicleType
from backend.settings import cab_ids, settings

_FLEET_SNAPSHOT: ContextVar[dict | None] = ContextVar("fleet_snapshot",
                                                      default=None)


def escort_id_pattern() -> str:
    return str(settings().get("escorts", {}).get("id_pattern", "ESC-{n:02d}"))


def format_escort_id(number: int) -> str:
    return escort_id_pattern().format(n=number)


def ensure_fleet_tables() -> None:
    from backend.db.session import engine

    for table in (VehicleType.__table__, Vehicle.__table__, Escort.__table__):
        table.create(engine, checkfirst=True)


def seed_fleet(session: Session) -> dict:
    """Seed the fleet tables once from the YAML configuration.

    Returns a report of what was created; a second call is a no-op, so admin
    changes made later are never overwritten.
    """
    report = {"vehicle_types": 0, "vehicles": 0, "escorts": 0}
    if session.scalars(select(VehicleType)).first() is not None:
        return report
    for name, values in settings()["cabs"].items():
        session.add(VehicleType(name=name, seats=values["seats"],
                                per_trip=values["per_trip"],
                                per_km=values["per_km"]))
        report["vehicle_types"] += 1
    session.flush()
    for name, ids in cab_ids().items():
        for vehicle_no in ids:
            session.add(Vehicle(vehicle_no=vehicle_no, vehicle_type=name))
            report["vehicles"] += 1
    for number in range(1, int(settings()["escorts"]["count"]) + 1):
        session.add(Escort(escort_id=format_escort_id(number)))
        report["escorts"] += 1
    session.flush()
    return report


def vehicle_types(session: Session) -> list[VehicleType]:
    return list(session.scalars(select(VehicleType).where(VehicleType.active)))


def vehicles_by_type(session: Session, active_only: bool = True) -> dict[str, list]:
    query = select(Vehicle)
    if active_only:
        query = query.where(Vehicle.active)
    grouped: dict[str, list[str]] = {}
    for vehicle in session.scalars(query):
        grouped.setdefault(vehicle.vehicle_type, []).append(vehicle.vehicle_no)
    return grouped


def all_vehicle_ids(session: Session) -> set[str]:
    return {v.vehicle_no for v in session.scalars(select(Vehicle))}


def escort_ids(session: Session, active_only: bool = True) -> list[str]:
    query = select(Escort.escort_id)
    if active_only:
        query = query.where(Escort.active)
    return list(session.scalars(query.order_by(Escort.escort_id)))


def _yaml_fleet() -> dict:
    """The legacy fleet shape built straight from settings.yaml."""
    config = settings()
    ids = cab_ids(config)
    return {
        "types": {name: {"seats": values["seats"], "per_trip": values["per_trip"],
                          "per_km": values["per_km"], "active": True}
                   for name, values in config["cabs"].items()},
        "vehicles": {name: list(ids[name]) for name in ids},
        "escorts": [format_escort_id(number)
                    for number in range(1, int(config["escorts"]["count"]) + 1)],
    }


def fleet_config(session: Session | None = None) -> dict:
    """Fleet snapshot: {"types", "vehicles", "escorts"}.

    Reads the seeded fleet tables; falls back to the YAML configuration when
    the tables are empty, so behaviour is identical before an admin manages
    the fleet.
    """
    snapshot = _FLEET_SNAPSHOT.get()
    if snapshot is not None:
        return snapshot
    if session is not None:
        types = session.scalars(select(VehicleType)).all()
        if types:
            return {
                "types": {t.name: {"seats": t.seats, "per_trip": t.per_trip,
                                    "per_km": t.per_km, "active": t.active}
                           for t in types},
                "vehicles": vehicles_by_type(session),
                "escorts": escort_ids(session),
            }
    return _yaml_fleet()


@contextmanager
def fleet_snapshot(session: Session | None = None) -> Generator[dict, None, None]:
    """Keep fleet reads consistent for the duration of a planning run."""
    snapshot = fleet_config(session)
    token = _FLEET_SNAPSHOT.set(snapshot)
    try:
        yield snapshot
    finally:
        _FLEET_SNAPSHOT.reset(token)


def cabs_config() -> dict[str, dict]:
    """Cab types as {name: {seats, per_trip, per_km}} from the snapshot."""
    fleet = fleet_config()
    return {name: values for name, values in fleet["types"].items()}


def cab_type_objects(session: Session | None = None,
                     broken: frozenset = frozenset()) -> list:
    """CabType objects for the planner/repair solver."""
    from backend.optimiser.router import CabType

    fleet = fleet_config(session)
    vehicles = fleet["vehicles"]
    return [CabType(name, values["seats"],
                    sum(v not in broken for v in vehicles.get(name, [])),
                    values["per_trip"], values["per_km"])
            for name, values in fleet["types"].items()]


def escort_id_list(session: Session | None = None) -> list[str]:
    return fleet_config(session)["escorts"]
