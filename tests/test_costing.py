"""The final drop's return leg to the office is costed in every plan."""
from datetime import date, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.db.models import Base, PlanRun, PiiVault, RosterAssignment, Trip, TripRider
from backend.domain.context import load_policy, office
from backend.geo.distance import road_km
from backend.optimiser.costing import add_return_legs
from backend.settings import settings

DAY = date(2027, 1, 4)


def _build_run(session, direction):
    run = PlanRun(service_date=DAY, run_type="CABS_ONLY", policy_hash="x")
    session.add(run)
    session.flush()
    session.add(PiiVault(token="EMP_0001", name_enc="n", phone_enc="p",
                        address_enc="a", home_enc="h", pickup_enc="k"))
    session.add(RosterAssignment(token="EMP_0001", service_date=DAY,
                                 shift_code="NIGHT"))
    trip = Trip(run_id=run.id, direction=direction, cab_type="SEDAN",
                 vehicle_no="SEDAN-01", escorted=False,
                 planned_start=datetime(2027, 1, 4, 7, 0),
                 planned_end=datetime(2027, 1, 4, 7, 30),
                 loaded_km=10, empty_km=1, cost=400)
    session.add(trip)
    session.flush()
    session.add(TripRider(trip_id=trip.id, token="EMP_0001", run_id=run.id,
                          direction=direction, seq=1,
                          planned_at=datetime(2027, 1, 4, 7, 25)))
    session.flush()
    return run, trip


def _scratch():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def test_return_leg_is_costed_after_a_final_drop(monkeypatch):
    engine = _scratch()
    point = (13.20, 80.15)
    monkeypatch.setattr("backend.optimiser.costing.decrypt", lambda _v: list(point))
    with Session(engine) as session:
        _run, trip = _build_run(session, "DROP")
        before_km, before_cost = trip.empty_km, trip.cost
        per_km = settings()["cabs"]["SEDAN"]["per_km"]

        added = add_return_legs(session, trip.run_id, load_policy())

    expected = road_km(point, office()) * per_km
    assert added == round(road_km(point, office()), 2)
    assert trip.empty_km == round(before_km + road_km(point, office()), 2)
    assert trip.cost == round(before_cost + expected, 2)
    engine.dispose()


def test_no_return_leg_after_a_final_pickup(monkeypatch):
    engine = _scratch()
    monkeypatch.setattr("backend.optimiser.costing.decrypt", lambda _v: [13.2, 80.15])
    with Session(engine) as session:
        _run, trip = _build_run(session, "PICKUP")
        before_km, before_cost = trip.empty_km, trip.cost

        added = add_return_legs(session, trip.run_id, load_policy())

    assert added == 0
    assert trip.empty_km == before_km and trip.cost == before_cost
    engine.dispose()


def test_only_the_last_trip_of_a_cab_gets_the_return_leg(monkeypatch):
    engine = _scratch()
    monkeypatch.setattr("backend.optimiser.costing.decrypt", lambda _v: [13.2, 80.15])
    with Session(engine) as session:
        run, first = _build_run(session, "DROP")
        session.add(RosterAssignment(token="EMP_0002", service_date=DAY,
                                     shift_code="NIGHT"))
        second = Trip(run_id=run.id, direction="PICKUP", cab_type="SEDAN",
                      vehicle_no="SEDAN-01", escorted=False,
                      planned_start=datetime(2027, 1, 4, 21, 0),
                      planned_end=datetime(2027, 1, 4, 21, 30),
                      loaded_km=8, empty_km=0, cost=350)
        session.add(second)
        session.flush()
        session.add(TripRider(trip_id=second.id, token="EMP_0002", run_id=run.id,
                              direction="PICKUP", seq=1,
                              planned_at=datetime(2027, 1, 4, 21, 10)))
        session.flush()
        before_km = first.empty_km

        added = add_return_legs(session, run.id, load_policy())

    # The cab's day ends with a pickup at the office: no return leg anywhere.
    assert added == 0
    assert first.empty_km == before_km
    engine.dispose()
