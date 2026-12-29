from datetime import datetime, timedelta

from backend.domain.policy import PICKUP
from backend.optimiser.repair import is_free, stop_times


def test_turnaround_gap_is_respected():
    start = datetime(2027, 1, 4, 20, 0)
    busy = [(start, start + timedelta(hours=1))]
    assert not is_free(busy, start + timedelta(minutes=65), start + timedelta(hours=2))
    assert is_free(busy, start + timedelta(minutes=70), start + timedelta(hours=2))


def test_pickup_times_increase_towards_office():
    end = datetime(2027, 1, 4, 21, 45)
    times = stop_times([(13.20, 80.15), (13.15, 80.15)], PICKUP, end,
                       end, end, (13.11, 80.15))
    assert times[0] < times[1] < end