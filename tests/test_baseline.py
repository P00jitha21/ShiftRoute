from datetime import datetime

from backend.domain.context import load_policy, office
from backend.domain.eligibility import Demand
from backend.domain.kpi import summarise
from backend.domain.policy import DROP, PICKUP
from backend.optimiser.baseline import manual_trips
from backend.settings import settings

WAVE = datetime(2027, 1, 4, 22, 0)


def rider(token, lat, protected):
    return Demand(token=token, shift_code="NIGHT", lat=lat, lng=80.15, protected=protected)


def test_man_is_moved_to_first_pickup():
    group = [rider("W", 13.20, True), rider("M", 13.15, False)]
    trip = manual_trips(group, PICKUP, WAVE, {}, office(), settings()["cabs"], 120)[0]
    assert [r.token for r in trip.riders] == ["M", "W"]
    assert not trip.escorted


def test_lone_woman_gets_an_escort():
    group = [rider("W", 13.15, True)]
    trips = manual_trips(group, DROP, WAVE, {}, office(), settings()["cabs"], 120)
    assert trips[0].escorted and summarise(trips, load_policy())["violations"] == 0


def test_manual_baseline_caps_fleet_and_reports_unplaced():
    group = [rider(f"M{i}", 13.15 + i * 0.001, False) for i in range(5)]
    unplaced = []
    trips = manual_trips(
        group, DROP, WAVE, {}, office(),
        {"SEDAN": {"seats": 4, "count": 1}}, 120, unplaced=unplaced)

    assert len(trips) == 1
    assert len(trips[0].riders) == 4
    assert len(unplaced) == 1
    assert summarise(trips, load_policy(), len(unplaced))["compliance_violations"] == 1


def test_manual_baseline_does_not_invent_an_escort(monkeypatch):
    # With the default hire_as_needed policy both plans carry the same riders;
    # only a count-capped baseline may drop a rider for lack of an escort.
    capped = {**settings(), "baseline": {"escort_policy": "count"}}
    monkeypatch.setattr("backend.optimiser.baseline.settings", lambda: capped)
    unplaced = []
    trips = manual_trips(
        [rider("W", 13.15, True)], DROP, WAVE, {}, office(),
        settings()["cabs"], 120, escorts_available=0, unplaced=unplaced)

    assert trips == []
    assert unplaced == ["W"]


def test_manual_baseline_hires_escorts_as_needed(monkeypatch):
    # The default baseline.escort_policy hire_as_needed: a protected rider is
    # carried with a hired escort instead of being left without a cab, so the
    # manual and optimised plans carry the same riders.
    monkeypatch.setattr("backend.optimiser.baseline.settings", lambda: settings())
    resources = {"cabs": {"SEDAN": [None] * 16, "MUV": [None] * 8}, "escorts": [None]}
    trips = manual_trips(
        [rider("W", 13.15, True)], DROP, WAVE, {}, office(),
        settings()["cabs"], 120, resource_state=resources)

    assert len(trips) == 1 and trips[0].escorted
    assert len(resources["escorts"]) == 1  # the hired slot was reused


def test_manual_baseline_shares_fleet_capacity_across_overlapping_waves():
    fleet = {"SEDAN": {"seats": 4, "count": 1}}
    resources = {"cabs": {"SEDAN": [None]}, "escorts": []}
    unplaced = []
    first = manual_trips(
        [rider("M1", 13.15, False)], DROP, WAVE, {}, office(), fleet, 120,
        resource_state=resources)
    second = manual_trips(
        [rider("M2", 13.16, False)], DROP, WAVE, {}, office(), fleet, 120,
        unplaced=unplaced, resource_state=resources)

    assert len(first) == 1
    assert second == []
    assert unplaced == ["M2"]