from datetime import date

from backend.domain.context import load_policy
from backend.optimiser.evaluate import evaluate


def test_evaluate_uses_persisted_trip_cost_and_distance(monkeypatch):
    day = date(2027, 1, 4)
    monkeypatch.setattr("backend.domain.eligibility.decrypt", lambda _value: [13.05, 80.15])
    monkeypatch.setattr("backend.safety.checker.decrypt", lambda _value: [13.05, 80.15])
    monkeypatch.setattr("backend.optimiser.router.planning_neighbors", lambda _tokens: {})
    data = {
        "employees": [{
            "token": "EMP_0001", "ref_hash": "digest", "gender": "M",
            "grade": "Associate", "team": "Ops", "primary_skill": "Voice",
            "other_skills": "", "eligible_shifts": "NIGHT", "night_consent": True,
            "opt_in": True, "declaration_signed": True, "transport_status": "ACTIVE",
            "grade_exception": False, "served_area": True, "area": "West",
            "h3_cell": "cell",
        }],
        "pii_vault": [{
            "token": "EMP_0001", "name_enc": "name", "phone_enc": "phone",
            "address_enc": "address", "home_enc": "home", "pickup_enc": "pickup",
        }],
        "availability": [],
        "roster_assignments": [{
            "token": "EMP_0001", "service_date": day, "shift_code": "NIGHT",
        }],
    }

    metrics, trips, unplaced = evaluate(data, day, load_policy())

    assert not unplaced
    assert len(trips) == 2
    assert metrics["total_cost"] == round(sum(trip.saved_cost for trip in trips))
    assert metrics["total_km"] == round(sum(trip.saved_km for trip in trips), 1)
