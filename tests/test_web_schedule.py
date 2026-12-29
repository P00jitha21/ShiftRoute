from datetime import date, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.api import web
from backend.db.models import (Availability, Base, PlanRun, RosterAssignment,
                               Trip)


def test_schedule_includes_past_today_and_future_data(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    test_sessions = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(web, "SessionLocal", test_sessions)
    monkeypatch.setattr(web.clock, "today", lambda: "2026-12-28")

    with test_sessions.begin() as session:
        past = date(2026, 12, 27)
        future = date(2026, 12, 30)
        session.add_all([
            RosterAssignment(token="EMP_1", service_date=past, shift_code="GEN"),
            Availability(token="EMP_1", service_date=past, status="OFFICE"),
            RosterAssignment(token="EMP_2", service_date=future, shift_code="UK"),
            PlanRun(id=1, service_date=past, run_type="CABS_ONLY", policy_hash="test"),
        ])
        session.add(Trip(
            id=1, run_id=1, direction="PICKUP", cab_type="SEDAN",
            vehicle_no="SEDAN-01", escorted=False, planned_start=datetime(2026, 12, 27),
            planned_end=datetime(2026, 12, 27), loaded_km=5, cost=100,
        ))

    result = web.schedule()

    assert result["today"] == date(2026, 12, 28)
    by_day = {item["service_date"]: item for item in result["days"]}
    assert by_day[past]["period"] == "past"
    assert by_day[past]["rostered"] == 1
    assert by_day[past]["availability"] == 1
    assert by_day[past]["plans"][0]["cabs"] == 1
    assert by_day[past]["plans"][0]["trips"] == 1
    assert by_day[date(2026, 12, 28)]["period"] == "today"
    assert by_day[future]["period"] == "future"

    all_plans = web.list_plans()
    dated_plans = web.list_plans(service_date=past)
    roster_dates = web.roster_dates()

    assert all_plans == [{
        "id": 1, "service_date": "2026-12-27",
        "type": "CABS_ONLY", "status": "DRAFT", "distance_source": None,
    }]
    assert dated_plans == all_plans
    assert roster_dates["today"] == "2026-12-28"
    assert roster_dates["dates"] == [
        {"service_date": "2026-12-30", "employees": 1},
        {"service_date": "2026-12-27", "employees": 1},
    ]
