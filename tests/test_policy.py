import pytest

from backend.domain.policy import DROP, PICKUP, Policy


@pytest.mark.parametrize("code,pickup,drop", [
    ("GEN", False, False), ("UK", False, True), ("US1", True, True),
    ("US2", True, True), ("NIGHT", True, True), ("EARLY", True, False),
])
def test_clause_2_1_1_windows(code, pickup, drop):
    p = Policy()
    assert p.cab_allowed(code, PICKUP) is pickup
    assert p.cab_allowed(code, DROP) is drop


def test_clause_2_2_1_doorstep():
    p = Policy()
    assert not p.is_doorstep("US1", PICKUP)
    assert p.is_doorstep("US1", DROP)
    assert p.is_doorstep("NIGHT", PICKUP)
    assert not p.is_doorstep("NIGHT", DROP)


def test_night_consent():
    p = Policy()
    assert not p.needs_consent("GEN")
    assert all(p.needs_consent(c) for c in ("UK", "US1", "US2", "NIGHT", "EARLY"))