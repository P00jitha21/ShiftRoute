from datetime import datetime

from backend.domain.cutoffs import legs, refusal

START = datetime(2027, 1, 4, 22, 0)
END = datetime(2027, 1, 5, 7, 0)
RULES = {"pickup_hours": 3, "drop_hours": 4}
BOTH = (True, True)


def check(at, wanted, current=BOTH):
    return refusal(START, END, at, current, wanted, RULES)


def test_wfh_cancels_both_legs():
    assert legs("WFH", True, True) == (False, False)


def test_change_before_cutoff_is_allowed():
    assert check(datetime(2027, 1, 4, 18, 0), (False, False)) is None


def test_late_pickup_change_is_refused():
    assert "Pickup" in check(datetime(2027, 1, 4, 20, 0), (False, True))


def test_drop_can_change_after_pickup_cutoff():
    assert check(datetime(2027, 1, 5, 2, 0), (True, False)) is None


def test_late_drop_change_is_refused():
    assert "Drop" in check(datetime(2027, 1, 5, 4, 0), (True, False))