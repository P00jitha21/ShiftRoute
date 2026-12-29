from datetime import datetime, timedelta

from agent.rules import rejections
from backend.api.main import app
from backend.domain.context import load_policy, office
from backend.domain.eligibility import Demand
from backend.domain.kpi import TripPlan, measure, summarise
from backend.domain.eligibility import Demand
from backend.domain.policy import PICKUP
from backend.optimiser.feasibility import Leg, fits

AT = datetime(2027, 1, 4, 20, 0)


def test_api_imports_and_has_routes():
    assert "/me/status" in app.openapi()["paths"]
    assert {"get", "patch"} == set(app.openapi()["paths"]["/me/status"])
    assert "get" in app.openapi()["paths"]["/assistant/me/trips"]
    assert "get" not in app.openapi()["paths"].get("/me/trips", {"get"}) or \
        "/me/trips" not in app.openapi()["paths"]


def test_rejection_answers_every_tool_call():
    calls = [{"id": "1", "name": "my_trips", "args": {}},
             {"id": "2", "name": "raise_ticket", "args": {}}]
    assert [m.tool_call_id for m in rejections(calls)] == ["1", "2"]


def test_cab_cannot_jump_across_the_city():
    first = Leg(AT, AT + timedelta(hours=1), office(), (12.92, 80.10))
    second = Leg(AT + timedelta(minutes=96), AT + timedelta(hours=3), (13.14, 79.91), office())
    assert not fits([first], second)


def test_arrival_buffer_is_applied_once():
    trip = TripPlan(PICKUP, AT, [Demand("M", "NIGHT", 13.05, 80.15, False)], "SEDAN", False)
    assert measure(trip, load_policy())["end"] == AT


def test_kpis_use_saved_trip_totals_and_count_unassigned_as_noncompliant():
    trip = TripPlan(
        PICKUP, AT, [Demand("M", "NIGHT", 13.05, 80.15, False)],
        "SEDAN", False, saved_km=42.5, saved_cost=615, saved_ride_min=31,
        saved_start=AT.replace(hour=19), saved_end=AT)

    metrics = summarise([trip], load_policy(), unplaced=2)

    assert metrics["total_km"] == 42.5
    assert metrics["total_cost"] == 615
    assert metrics["max_ride_min"] == 31
    assert metrics["violations"] == metrics["compliance_violations"] == 2
    assert metrics["unplaced"] == 2
