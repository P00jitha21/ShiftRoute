from copy import deepcopy
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from backend.api import assistant, main
from backend.api.store import LoginAttempt
from backend.db import session as db_session
from backend.db.models import (Availability, Base, Disruption, Employee, PlanRun,
                               RosterAssignment, SafetyCheck, Trip, TripRider,
                               Unassigned)
from backend.domain.context import load_policy
from backend.domain.policy import PICKUP, Policy
from backend.optimiser.repair import _excluded
from backend.safety.checker import check_run, publish, source_fingerprint


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def test_publish_rejects_stale_roster_fingerprint():
    engine = _engine()
    factory = sessionmaker(engine, expire_on_commit=False)
    day = date(2027, 1, 4)
    with factory() as session:
        run = PlanRun(service_date=day, run_type="CABS_ONLY",
                      policy_hash=source_fingerprint(session, day))
        session.add(run)
        session.commit()
        run_id = run.id
        session.add(RosterAssignment(token="EMP_1", service_date=day,
                                     shift_code="US1"))
        session.commit()
    with factory() as session:
        with pytest.raises(ValueError, match="Planning inputs changed"):
            publish(session, run_id, "admin")
    engine.dispose()


def test_plan_detail_compliance_includes_unassigned_riders(monkeypatch):
    engine = _engine()
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(main, "SessionLocal", factory)
    with factory() as session:
        day = date(2027, 1, 4)
        run = PlanRun(service_date=day, run_type="CABS_ONLY", policy_hash="test")
        session.add(run)
        session.flush()
        trip = Trip(run_id=run.id, direction="PICKUP", cab_type="SEDAN",
                    vehicle_no="SEDAN-01", escorted=False, escort_no=None,
                    planned_start=datetime(2027, 1, 4, 1),
                    planned_end=datetime(2027, 1, 4, 2), loaded_km=1,
                    cost=1, safety_verdict="PASS", published=True)
        session.add(trip)
        session.flush()
        session.add(TripRider(trip_id=trip.id, token="SERVED", run_id=run.id,
                              direction="PICKUP", seq=1,
                              planned_at=datetime(2027, 1, 4, 1, 30)))
        session.add(Unassigned(run_id=run.id, token="UNPLACED",
                               direction="PICKUP", reason="NO_CAB"))
        session.commit()
        run_id = run.id

    details = main.plan_detail(run_id, None)
    assert details["safety_compliance_pct"] == 50
    engine.dispose()


def test_source_fingerprint_tracks_availability_policy_and_outages():
    engine = _engine()
    factory = sessionmaker(engine)
    day = date(2027, 1, 4)
    policy = load_policy()
    changed_rules = deepcopy(policy.rules)
    changed_rules["max_ride_min"]["value"] += 1
    changed_policy = Policy(changed_rules, policy.shifts)
    with factory() as session:
        initial = source_fingerprint(session, day, policy)
        assert source_fingerprint(session, day, changed_policy) != initial
        session.add(Availability(token="EMP_1", service_date=day,
                                 status="OFFICE", status_source="IMPORT"))
        session.flush()
        after_availability = source_fingerprint(session, day, policy)
        assert after_availability != initial
        session.add(Disruption(service_date=day, kind="CAB_BREAKDOWN",
                               ref="SEDAN-01", base_run_id=1,
                               created_by="test", created_at=datetime(2027, 1, 4, 8)))
        session.flush()
        assert source_fingerprint(session, day, policy) != after_availability
    engine.dispose()


def test_checker_records_current_demand_missing_from_trips(monkeypatch):
    engine = _engine()
    factory = sessionmaker(engine, expire_on_commit=False)
    day = date(2027, 1, 4)
    with factory() as session:
        session.add(Employee(
            token="EMP_1", ref_hash="hash", gender="M", grade="Associate",
            team="Ops", primary_skill="Voice", other_skills="",
            eligible_shifts="US1", night_consent=True, opt_in=True,
            declaration_signed=True, transport_status="ACTIVE",
            grade_exception=False, served_area=True, area="Porur", h3_cell="x"))
        run = PlanRun(service_date=day, run_type="CABS_ONLY", policy_hash="test")
        session.add(run)
        session.flush()
        monkeypatch.setattr(
            "backend.domain.context.day_demand",
            lambda *_args: ({(PICKUP, "EMP_1"): object()}, {}))
        check_run(session, run.id)
        unassigned = session.scalars(select(Unassigned).where(
            Unassigned.run_id == run.id)).all()
        assert [(row.direction, row.token, row.reason) for row in unassigned] == [
            (PICKUP, "EMP_1", "NOT_COVERED")]
    engine.dispose()


def test_checker_blocks_unknown_cab_and_outaged_escort():
    engine = _engine()
    factory = sessionmaker(engine, expire_on_commit=False)
    day = date(2027, 1, 4)
    future = datetime(2099, 1, 1)
    with factory() as session:
        run = PlanRun(service_date=day, run_type="CABS_ONLY", policy_hash="test")
        session.add(run)
        session.flush()
        cab_trip = Trip(run_id=run.id, direction="PICKUP", cab_type="SEDAN",
                        vehicle_no="UNKNOWN", escorted=False, escort_no=None,
                        planned_start=future, planned_end=future + timedelta(minutes=30),
                        loaded_km=1, cost=1, published=True)
        escort_trip = Trip(run_id=run.id, direction="PICKUP", cab_type="SEDAN",
                           vehicle_no="SEDAN-01", escorted=True, escort_no="ESC-01",
                           planned_start=future, planned_end=future + timedelta(minutes=30),
                           loaded_km=1, cost=1)
        session.add_all((cab_trip, escort_trip))
        session.flush()
        session.add(Disruption(service_date=day, kind="ESCORT_UNAVAILABLE",
                               ref="ESC-01", base_run_id=run.id,
                               created_by="test", created_at=datetime.now()))
        session.flush()
        check_run(session, run.id)
        failures = {(row.trip_id, row.rule_key): row.detail
                    for row in session.scalars(select(SafetyCheck))}
        assert "unknown cab" in failures[(cab_trip.id, "vehicle_assigned")]
        assert "unavailable" in failures[(escort_trip.id, "escort_assigned")]
        assert not cab_trip.published
    engine.dispose()


def test_outage_restore_events_reinstate_resources():
    engine = _engine()
    factory = sessionmaker(engine)
    day = date(2027, 1, 4)
    earlier = datetime(2027, 1, 4, 10)
    later = earlier + timedelta(hours=2)
    with factory() as session:
        session.add_all([
            Disruption(service_date=day, kind="CAB_BREAKDOWN", ref="SEDAN-01",
                       base_run_id=1, created_by="test", created_at=earlier),
            Disruption(service_date=day, kind="CAB_RESTORED", ref="SEDAN-01",
                       base_run_id=1, created_by="test", created_at=later),
            Disruption(service_date=day, kind="ESCORT_UNAVAILABLE", ref="ESC-01",
                       base_run_id=1, created_by="test", created_at=earlier),
        ])
        session.flush()
        assert _excluded(session, day, "CAB_BREAKDOWN") == set()
        assert _excluded(session, day, "ESCORT_UNAVAILABLE") == {"ESC-01"}
    engine.dispose()


def test_legacy_availability_table_migration_defaults_rows_to_imported(monkeypatch):
    engine = create_engine("sqlite://")
    monkeypatch.setattr(db_session, "engine", engine)
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE availability (token VARCHAR(16), service_date DATE, "
            "status VARCHAR(10), need_pickup BOOLEAN, need_drop BOOLEAN, "
            "PRIMARY KEY (token, service_date))"))
        connection.execute(text(
            "INSERT INTO availability VALUES "
            "('EMP_1', '2027-01-04', 'HOLIDAY', 0, 0)"))
    db_session.migrate_availability_source()
    with engine.connect() as connection:
        source = connection.execute(text(
            "SELECT status_source FROM availability WHERE token = 'EMP_1'")).scalar_one()
    assert source == "IMPORT"
    engine.dispose()


@pytest.mark.parametrize("status", ["WEEK_OFF", "HOLIDAY", "ON_LEAVE"])
def test_imported_non_working_status_cannot_be_overwritten_by_employee(monkeypatch, status):
    engine = _engine()
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(assistant, "SessionLocal", factory)
    monkeypatch.setattr(assistant, "recheck_published_plan", lambda *_a: "checked")
    day = date(2027, 1, 4)
    with factory() as session:
        session.add_all([
            RosterAssignment(token="EMP_1", service_date=day, shift_code="US1"),
            Availability(token="EMP_1", service_date=day, status=status,
                         status_source="IMPORT"),
        ])
        session.commit()
    with pytest.raises(HTTPException) as exc:
        assistant.patch_my_status(
            assistant.StatusPatch(service_date=day, status="OFFICE"),
            SimpleNamespace(emp_token="EMP_1", username="employee"))
    assert exc.value.status_code == 409
    with factory() as session:
        assert session.get(Availability, ("EMP_1", day)).status == status
    engine.dispose()


def test_login_lockout_persists_per_username_and_client(monkeypatch):
    engine = _engine()
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(main, "settings", lambda: {
        "auth": {"login_attempt_limit": 2, "login_window_seconds": 300,
                 "login_lockout_seconds": 300}})

    def request_from(address):
        return Request({"type": "http", "client": (address, 1234), "headers": []})

    body = main.Login(username="missing", password="bad")
    for _ in range(2):
        with pytest.raises(HTTPException) as exc:
            main.login(body, request_from("192.0.2.1"))
        assert exc.value.status_code == 401
    with pytest.raises(HTTPException) as locked:
        main.login(body, request_from("192.0.2.1"))
    assert locked.value.status_code == 429
    with pytest.raises(HTTPException) as other_address:
        main.login(body, request_from("192.0.2.2"))
    assert other_address.value.status_code == 401
    with factory() as session:
        assert session.get(LoginAttempt, ("missing", "192.0.2.1")) is not None
    engine.dispose()
