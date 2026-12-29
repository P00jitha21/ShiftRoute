from datetime import date, datetime, timedelta

from backend.domain.policy import PICKUP, Policy


def build_waves(codes: set[str], direction: str, service_date: date,
                policy: Policy) -> list[tuple[datetime, set[str]]]:
    """Group shifts that can share a cab. Returns (office arrival or departure, shifts)."""
    index = 0 if direction == PICKUP else 1
    times = sorted((policy.shift_times(c, service_date)[index], c) for c in codes)
    groups: list[list[tuple[datetime, str]]] = []
    for at, code in times:
        if groups:
            first, last = groups[-1][0][0], at
            if direction == PICKUP:
                arrival = first - timedelta(minutes=policy.value("arrive_early_target"))
                fits = last - arrival <= timedelta(minutes=policy.value("arrive_early_max"))
            else:
                leave = last + timedelta(minutes=policy.value("drop_buffer_min"))
                fits = leave - first <= timedelta(minutes=policy.value("drop_wait_max"))
            if fits:
                groups[-1].append((at, code))
                continue
        groups.append([(at, code)])

    waves = []
    for group in groups:
        if direction == PICKUP:
            at = group[0][0] - timedelta(minutes=policy.value("arrive_early_target"))
        else:
            at = group[-1][0] + timedelta(minutes=policy.value("drop_buffer_min"))
        waves.append((at, {code for _, code in group}))
    return waves