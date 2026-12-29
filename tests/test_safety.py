from datetime import date, datetime
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.db.models import (Availability, Base, Employee, PlanRun,
                               RosterAssignment, Trip, TripRider)
from backend.domain.eligibility import Demand
from backend.domain.policy import DROP
from backend.optimiser.router import CabType, solve_wave
from backend.safety.checker import check_run

OFFICE = (13.1143, 80.1548)
CABS = [CabType("SEDAN", 4, 3, 250, 14)]
AT = datetime(2027, 1, 5, 4, 0)


def rider(token, protected, lat):
    return Demand(token, "US1", lat, 80.156, protected)


def solve(riders, escorts):
    return solve_wave(riders, DROP, AT, OFFICE, CABS, escorts, 120)


def test_women_get_down_before_the_man():
    routes, left = solve(
        [rider("W1", True, 13.04), rider("W2", True, 13.05), rider("M1", False, 13.06)], 0)
    assert not left and len(routes) == 1
    assert routes[0].tokens[-1] == "M1" and not routes[0].escorted


def test_cancelled_man_forces_escort_then_block():
    women = [rider("W1", True, 13.04), rider("W2", True, 13.05)]
    routes, left = solve(women, 1)
    assert not left and all(r.escorted for r in routes)
    routes, left = solve(women, 0)
    assert not routes and set(left.values()) == {"DISPATCH_BLOCKED_NO_ESCORT"}


def test_checker_rejects_hand_made_bad_trip():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    day = date(2027, 1, 4)
    with Session(engine) as s:
        for token, gender in (("M1", "M"), ("W1", "F")):
            s.add(Employee(
                token=token, ref_hash=token, gender=gender, grade="Associate",
                team="Ops", primary_skill="Voice", eligible_shifts="US1",
                night_consent=True, opt_in=True, declaration_signed=True,
                transport_status="ACTIVE", served_area=True, area="Porur", h3_cell="x"))
            s.add(RosterAssignment(token=token, service_date=day, shift_code="US1"))
        s.add(PlanRun(id=1, service_date=day, run_type="CABS_ONLY", policy_hash="t"))
        s.add(Trip(id=1, run_id=1, direction=DROP, cab_type="SEDAN", vehicle_no="S-1",
                   escorted=False, planned_start=AT, planned_end=AT.replace(minute=40),
                   loaded_km=10, cost=400))
        for seq, token in enumerate(("M1", "W1"), start=1):
            s.add(TripRider(trip_id=1, token=token, run_id=1, direction=DROP, seq=seq,
                            planned_at=AT.replace(minute=20 * seq)))
        s.flush()
        assert check_run(s, 1)[1] == "DISPATCH_BLOCKED"


def test_published_safety_ignores_riders_who_are_no_longer_travelling(monkeypatch):
    from backend.domain.policy import PICKUP
    from backend.safety import checker

    day = date(2027, 1, 4)
    start = datetime(2027, 1, 4, 9, 30)
    finish = datetime(2027, 1, 4, 9, 20)
    riders = [
        (SimpleNamespace(token="W1", planned_at=datetime(2027, 1, 4, 8, 30)),
         SimpleNamespace(gender="F")),
        (SimpleNamespace(token="M1", planned_at=datetime(2027, 1, 4, 8, 30)),
         SimpleNamespace(token="M1", gender="M", grade="Associate", grade_exception=False,
                          opt_in=True, declaration_signed=True,
                          transport_status="ACTIVE", served_area=True,
                          night_consent=True)),
    ]
    assignments = {
        "M1": SimpleNamespace(shift_code="GEN"),
    }

    class Session:
        def execute(self, _query):
            return SimpleNamespace(all=lambda: riders)

        def get(self, model, key):
            if model is RosterAssignment:
                return assignments.get(key[0])
            if model is Availability:
                return None
            raise AssertionError(f"Unexpected lookup: {model}")

    monkeypatch.setattr(
        "backend.domain.context.day_demand",
        lambda *_args: ({(PICKUP, "M1")}, []),
    )
    run = SimpleNamespace(status="PUBLISHED", service_date=day)
    trip = SimpleNamespace(
        id=1, direction=PICKUP, escorted=False, cab_type="SEDAN",
        planned_start=start.replace(hour=8), planned_end=finish,
        vehicle_no="SEDAN-01", escort_no=None,
    )
    policy = checker.load_policy()

    result = checker._check_trip(
        Session(), trip, run, policy, [], {1: None}, {"SEDAN": {"SEDAN-01"}},
        {"ESC-01"}, set(), set(), datetime(2027, 1, 4, 7), False,
    )

    assert result["no_first_or_last"] == (True, "")