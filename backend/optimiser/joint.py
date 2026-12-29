"""Closed loop: propose a roster, route it, keep only real improvements."""
from datetime import timedelta

from backend.db.models import Employee, RosterAssignment
from backend.domain.context import day_demand
from backend.domain.policy import DROP, PICKUP
from backend.geo.graph import planning_neighbors
from backend.optimiser.evaluate import evaluate
from backend.optimiser.roster import Person, propose
from backend.optimiser.waves import build_waves
from backend.settings import settings


def people_for(data, riders, day, policy) -> list:
    minimum_rest = timedelta(hours=settings()["joint"]["min_rest_hours"])
    roster = data[RosterAssignment.__table__.name]
    today = {r["token"]: r["shift_code"] for r in roster if r["service_date"] == day}
    previous = {}
    for row in sorted(roster, key=lambda r: r["service_date"]):
        if row["service_date"] < day:
            previous[row["token"]] = (row["shift_code"], row["service_date"])
    following = {}
    for row in sorted(roster, key=lambda r: r["service_date"], reverse=True):
        if row["service_date"] > day:
            following[row["token"]] = (row["shift_code"], row["service_date"])
    rider_tokens = {token for _direction, token in riders}

    people = []
    for emp in data[Employee.__table__.name]:
        token = emp["token"]
        if token not in today:
            continue
        protected = policy.is_protected(emp["gender"])
        allowed = set()
        for code in (emp["eligible_shifts"] or "").split(";"):
            if code not in settings()["shifts"]:
                continue
            if protected and policy.needs_consent(code) and not emp["night_consent"]:
                continue
            if token in previous:
                last_end = policy.shift_times(*previous[token])[1]
                if policy.shift_times(code, day)[0] - last_end < minimum_rest:
                    continue
            if token in following and (policy.shift_times(*following[token])[0]
                                       - policy.shift_times(code, day)[1]) < minimum_rest:
                continue
            allowed.add(code)
        people.append(Person(token, emp["area"] or "", protected, emp["primary_skill"],
                             today[token], frozenset(allowed), token in rider_tokens))
    return people


def wave_keys(day, policy) -> dict:
    waves_of = {}
    for direction in (PICKUP, DROP):
        codes = [c for c in settings()["shifts"] if policy.cab_allowed(c, direction)]
        for wave_at, wave_codes in build_waves(codes, direction, day, policy):
            for code in wave_codes:
                waves_of.setdefault(code, []).append((direction, wave_at))
    return waves_of


def score(kpis) -> tuple:
    noncompliant = kpis.get(
        "compliance_violations", kpis["violations"] + kpis.get("blocked_trips", 0))
    return noncompliant, kpis["total_cost"]


def optimise(session, data, day, policy, max_tries: int | None = None):
    """Returns (before kpis, after kpis, {token: new shift})."""
    config = settings()["joint"]
    max_tries = config["max_tries"] if max_tries is None else max_tries
    riders, _wave_of = day_demand(session, day, policy)
    people = people_for(data, riders, day, policy)
    by_token = {p.token: p for p in people}

    before, trips, unplaced = evaluate(data, day, policy)
    best, changes = before, {}

    proposal = propose(people, wave_keys(day, policy))
    if proposal:
        kpis, new_trips, new_unplaced = evaluate(data, day, policy, proposal)
        if score(kpis) < score(best):
            best, changes, trips, unplaced = kpis, proposal, new_trips, new_unplaced

    tries = 0
    neighbors = planning_neighbors([p.token for p in people])
    for _pass in range(config["passes"]):
        targets = set(unplaced)
        for trip in trips:
            if trip.escorted:
                targets.update(r.token for r in trip.riders if r.protected)

        for token in sorted(targets):
            target = by_token[token]
            mine = changes.get(token, target.current)
            near = set(neighbors.get(token, []))
            ordered_people = sorted(people, key=lambda p: (p.token not in near, p.token))
            for other in ordered_people:
                theirs = changes.get(other.token, other.current)
                if (tries >= max_tries or other.skill != target.skill or theirs == mine
                        or not other.rider or theirs not in target.allowed
                        or mine not in other.allowed):
                    continue
                trial = {**changes, token: theirs, other.token: mine}
                tries += 1
                kpis, new_trips, new_unplaced = evaluate(data, day, policy, trial)
                if score(kpis) < score(best):
                    best, changes, trips, unplaced = kpis, trial, new_trips, new_unplaced
                    break
    return before, best, changes