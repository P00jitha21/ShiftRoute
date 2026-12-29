"""Tests for the PS-29 fixes: fleet, sessions, weekly roster, holidays, peak cap."""
import json
from datetime import date, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

import backend.api.security as security
from backend.api import admin as admin_api
from backend.api.security import issue_token, read_token
from backend.db import session as db_session
from backend.db.models import (Availability, Base, Employee, Holiday, PlanRun,
                               RosterAssignment, RunKpi, ShiftRequirement,
                               Trip, TripRider, Vehicle, VehicleType)
from backend.domain import fleet
from backend.domain.eligibility import exclusion_reason, holiday_teams
from backend.domain.policy import Policy
from backend.domain.context import load_policy
from backend.optimiser.weekly import apply_week, build_week

DAY = date(2027, 1, 4)


@pytest.fixture()
def scratch(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "engine", engine)
    monkeypatch.setattr(fleet, "SessionLocal", factory) if hasattr(fleet, "SessionLocal") else None
    yield factory
    engine.dispose()


# --- Fleet repository --------------------------------------------------------


def test_fleet_seeds_once_from_yaml(scratch):
    with scratch() as session:
        first = fleet.seed_fleet(session)
        second = fleet.seed_fleet(session)  # no-op: admin changes stay
        config = fleet.fleet_config(session)

    assert first["vehicle_types"] == 2 and first["vehicles"] == 24
    assert first["escorts"] == 2
    assert second == {"vehicle_types": 0, "vehicles": 0, "escorts": 0}
    assert sorted(config["types"]) == ["MUV", "SEDAN"]
    assert config["vehicles"]["SEDAN"][0] == "SEDAN-01"
    assert config["escorts"] == ["ESC-01", "ESC-02"]


def test_fleet_changes_flow_through_the_repository(scratch):
    with scratch() as session:
        fleet.seed_fleet(session)
        session.add(Vehicle(vehicle_no="SEDAN-24", vehicle_type="SEDAN"))
        session.get(Vehicle, "SEDAN-01").active = False
        session.commit()
        vehicles = fleet.vehicles_by_type(session)
        all_ids = fleet.all_vehicle_ids(session)

    assert "SEDAN-24" in vehicles["SEDAN"]
    assert "SEDAN-01" not in vehicles["SEDAN"]
    assert "SEDAN-01" in all_ids  # deactivated vehicles are still known


def test_empty_fleet_tables_fall_back_to_yaml(scratch):
    with scratch() as session:
        config = fleet.fleet_config(session)
    assert config["types"]["SEDAN"]["seats"] == 4
    assert config["vehicles"]["MUV"][0] == "MUV-01"


# --- Peak ride cap (clause 2.3.4) ---------------------------------------------


def test_peak_ride_cap_uses_the_policy_allowance():
    policy = load_policy()
    peak = datetime(2027, 1, 4, 18, 30)   # inside peak_windows [[17,20]]
    off_peak = datetime(2027, 1, 4, 14, 0)
    assert policy.ride_cap(peak) == 150
    assert policy.ride_cap(off_peak) == 120


# --- Holidays -----------------------------------------------------------------


def test_holiday_excludes_the_whole_site_or_one_team(scratch):
    policy = load_policy()
    emp = Employee(token="EMP_0001", ref_hash="x", gender="F", grade="Associate",
                   team="Ops", primary_skill="Voice", other_skills="",
                   eligible_shifts="NIGHT", night_consent=True, opt_in=True,
                   declaration_signed=True, transport_status="ACTIVE",
                   grade_exception=False, served_area=True, area="West",
                   h3_cell="c")
    with scratch() as session:
        session.add_all([
            Holiday(site="AMB", team="", service_date=DAY, name="Regional holiday"),
            Holiday(site="AMB", team="Ops", service_date=DAY + timedelta(days=1),
                    name="Ops offsite"),
        ])
        session.commit()
        site_teams = holiday_teams(session, DAY)
        ops_teams = holiday_teams(session, DAY + timedelta(days=1))

    assert "" in site_teams
    assert exclusion_reason(emp, None, "NIGHT", "PICKUP", policy,
                            holidays=site_teams) == "HOLIDAY"
    # Only the Ops team is off on the following day.
    other = type(emp)(token="EMP_0002", ref_hash="y", gender="M", grade="Associate",
                       team="Voice", primary_skill="Voice", other_skills="",
                       eligible_shifts="NIGHT", night_consent=True, opt_in=True,
                       declaration_signed=True, transport_status="ACTIVE",
                       grade_exception=False, served_area=True, area="West",
                       h3_cell="c")
    assert exclusion_reason(other, None, "NIGHT", "PICKUP", policy,
                            holidays=ops_teams) is None
    assert exclusion_reason(emp, None, "NIGHT", "PICKUP", policy,
                            holidays=ops_teams) == "HOLIDAY"


def test_deactivated_employee_is_excluded():
    emp = Employee(token="T", ref_hash="x", gender="M", grade="Associate",
                   team="Ops", primary_skill="Voice", other_skills="",
                   eligible_shifts="NIGHT", night_consent=True, opt_in=True,
                   declaration_signed=True, transport_status="ACTIVE",
                   grade_exception=False, served_area=True, area="West",
                   h3_cell="c", active=False)
    reason = exclusion_reason(emp, None, "NIGHT", "PICKUP", load_policy())
    assert reason == "DEACTIVATED"


# --- Sessions (gap 3) ----------------------------------------------------------


@pytest.fixture()
def session_db(monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("API_SECRET", Fernet.generate_key().decode())
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(security, "SessionLocal", factory)
    from backend.api.store import LoginAttempt, UserAccount, UserSession

    with factory() as session:
        session.add(UserAccount(username="admin", password_hash="h", role="admin"))
        session.commit()
    yield factory
    engine.dispose()


def test_token_carries_a_server_side_session(session_db):
    token = issue_token("admin", "127.0.0.1")
    payload = read_token(token)
    assert payload["sub"] == "admin" and payload["sid"]

    class Request:
        credentials = type("C", (), {"credentials": token})()

    user = security.current_user(Request.credentials)
    assert user.username == "admin" and user.session_id == payload["sid"]


def test_logout_revokes_the_session_server_side(session_db):
    token = issue_token("admin")
    result = security.logout(token)
    assert result["ended"] is True

    class Request:
        credentials = type("C", (), {"credentials": token})()

    with pytest.raises(HTTPException) as exc:
        security.current_user(Request.credentials)
    assert exc.value.status_code == 401


def test_idle_and_expired_sessions_are_rejected(session_db, monkeypatch):
    token = issue_token("admin")
    payload = read_token(token)
    with security.SessionLocal() as session_db_row:
        from backend.api.store import UserSession

        row = session_db_row.get(UserSession, payload["sid"])
        row.last_seen_at = datetime.now() - timedelta(hours=3)  # beyond idle limit
        session_db_row.commit()

    class Request:
        credentials = type("C", (), {"credentials": token})()

    with pytest.raises(HTTPException) as idle_error:
        security.current_user(Request.credentials)
    assert "inactivity" in idle_error.value.detail

    token2 = issue_token("admin")
    payload2 = read_token(token2)
    with security.SessionLocal() as session_db_row:
        row = session_db_row.get(UserSession, payload2["sid"])
        row.expires_at = datetime.now() - timedelta(minutes=1)
        session_db_row.commit()
    class Request2:
        credentials = type("C", (), {"credentials": token2})()

    with pytest.raises(HTTPException):
        security.current_user(Request2.credentials)


def test_session_limit_revokes_the_oldest(session_db):
    for _ in range(7):  # max_sessions_per_user is 5
        issue_token("admin")
    from sqlalchemy import select as _select

    from backend.api.store import UserSession

    with security.SessionLocal() as session:
        rows = session.scalars(_select(UserSession).where(
            UserSession.username == "admin")).all()
        live = [r for r in rows if r.revoked_at is None]
    assert len(live) == 5


def test_password_change_revokes_everywhere(session_db):
    tokens = [issue_token("admin") for _ in range(3)]
    revoked = security.revoke_user_sessions("admin")
    assert revoked == 3
    for token in tokens:
        result = security.logout(token)
        assert result["ended"] is False  # already revoked


# --- Weekly roster (gap 1) ------------------------------------------------------


@pytest.fixture()
def weekly_db(scratch):
    with scratch() as session:
        fleet.seed_fleet(session)
        session.add_all([
            Holiday(site="AMB", team="Ops", service_date=DAY + timedelta(days=2),
                    name="Ops offsite"),
            ShiftRequirement(service_date=DAY, shift_code="GEN", skill="Voice",
                             min_headcount=2),
            ShiftRequirement(service_date=DAY + timedelta(days=1),
                             shift_code="GEN", skill="Voice", min_headcount=2),
            Availability(token="EMP_0002", service_date=DAY,
                         status="ON_LEAVE", status_source="IMPORT"),
        ])
        people = []
        for index in range(1, 5):
            people.append(Employee(
                token=f"EMP_{index:04d}", ref_hash=f"x{index}", gender="M"[0] if index % 2 else "F",
                grade="Associate", team="Ops", primary_skill="Voice",
                other_skills="", eligible_shifts="GEN;EARLY",
                night_consent=True, opt_in=True, declaration_signed=True,
                transport_status="ACTIVE", grade_exception=False,
                served_area=True, area="West", h3_cell=f"c{index}"))
        session.add_all(people)
        session.add(RosterAssignment(token="EMP_0001", service_date=DAY,
                                     shift_code="GEN"))
        session.commit()
    return scratch


def test_weekly_roster_respects_headcount_leave_and_offs(weekly_db):
    policy = load_policy()
    with weekly_db() as session:
        result = build_week(session, DAY, policy)

        assignments = {(a["token"], a["service_date"]): a["shift_code"]
                       for a in result["assignments"]}
    # Required headcount: two GEN/Voice people each of the first two days.
    day1 = [t for (t, d), s in assignments.items()
            if str(d) == str(DAY) and s == "GEN"]
    assert len(day1) == 2
    assert "EMP_0002" not in day1  # on leave: cannot count as present
    # Weekly offs: nobody works all seven days.
    days_worked = {}
    for (token, day_str) in assignments:
        days_worked[token] = days_worked.get(token, 0) + 1
    assert all(days <= 6 for days in days_worked.values())
    assert result["applied"] is False


def test_weekly_roster_records_shortfalls_instead_of_failing(weekly_db):
    policy = load_policy()
    with weekly_db() as session:
        session.add(ShiftRequirement(service_date=DAY + timedelta(days=3),
                                     shift_code="GEN", skill="Nobody",
                                     min_headcount=4))
        session.commit()
        result = build_week(session, DAY, policy)
    assert any(row["skill"] == "Nobody" and row["assigned"] == 0
               for row in result["shortfalls"])


def test_apply_week_replaces_the_week_after_approval(weekly_db):
    policy = load_policy()
    with weekly_db() as session:
        result = build_week(session, DAY, policy)
        count = apply_week(session, result, "test-admin")
        session.commit()
        rows = session.scalars(select(RosterAssignment).where(
            RosterAssignment.service_date.between(DAY, DAY + timedelta(days=6)))).all()
    assert count == len(rows)
    assert len(rows) >= 2


# --- KPIs per run (gap 7) --------------------------------------------------------


def test_run_kpis_are_saved_and_served(scratch, monkeypatch):
    from backend.domain.kpi import summarise_run

    with scratch() as session:
        run = PlanRun(service_date=DAY, run_type="CABS_ONLY", policy_hash="x")
        session.add(run)
        session.flush()
        session.add(Trip(run_id=run.id, direction="PICKUP", cab_type="SEDAN",
                         vehicle_no="SEDAN-01", escorted=False, published=True,
                         safety_verdict="PASS",
                         planned_start=datetime(2027, 1, 4, 17),
                         planned_end=datetime(2027, 1, 4, 18),
                         loaded_km=10, empty_km=2, cost=400))
        session.flush()
        session.add(TripRider(trip_id=session.scalars(
            select(Trip.id)).first(), token="EMP_0001", run_id=run.id,
            direction="PICKUP", seq=1, planned_at=datetime(2027, 1, 4, 17, 30)))
        session.flush()
        kpis = summarise_run(session, run.id)
        session.merge(RunKpi(run_id=run.id, kpis=json.dumps(kpis)))
        session.commit()

    assert kpis["riders_carried"] == 1
    assert kpis["riders_served_pct"] == 100
    assert kpis["blocked_trips"] == 0


# --- Vehicle status at any time (gap 8) -------------------------------------------


def test_breakdown_can_be_recorded_before_any_plan(scratch, monkeypatch):
    with scratch() as session:
        fleet.seed_fleet(session)
        session.commit()
    monkeypatch.setattr(admin_api, "SessionLocal", scratch)
    monkeypatch.setattr(admin_api, "recheck_future_published_plans", lambda *a: [])
    monkeypatch.setattr(admin_api, "_recheck", lambda actor: [])
    body = admin_api.VehicleStatusIn(active=False, service_date=DAY)
    result = admin_api.set_vehicle_status("SEDAN-01", body, user=_fake_admin())
    with scratch() as session:
        assert session.get(Vehicle, "SEDAN-01").active is False


def _fake_admin():
    class User:
        username = "test-admin"

    return User()
