"""Shared loading of policy, office location and the day's cab demand."""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Generator

import yaml

from backend.domain.eligibility import demand_for
from backend.domain.policy import DROP, PICKUP, Policy
from backend.optimiser.waves import build_waves
from backend.settings import ROOT, settings

_POLICY_SNAPSHOT: ContextVar[Policy | None] = ContextVar("policy_snapshot", default=None)


def load_policy() -> Policy:
    snapshot = _POLICY_SNAPSHOT.get()
    if snapshot is not None:
        return snapshot
    with open(ROOT / "config" / "policy.yaml", encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    if not isinstance(document, dict) or not isinstance(document.get("rules"), dict):
        raise ValueError("policy.yaml must contain a rules mapping")
    rules = document["rules"]
    required = ("pickup_window", "drop_window", "doorstep_window", "consent_window",
                "eligible_grades", "protected_genders", "women_before_men",
                "no_first_or_last", "max_ride_min", "arrive_early_target",
                "arrive_early_max", "drop_buffer_min", "drop_wait_max")
    missing = [key for key in required if not isinstance(rules.get(key), dict)
               or "value" not in rules[key]]
    if missing:
        raise ValueError(f"policy.yaml is missing rules: {', '.join(missing)}")
    return Policy(rules, settings()["shifts"])


@contextmanager
def policy_snapshot(policy: Policy | None = None) -> Generator[Policy, None, None]:
    """Keep nested policy reads consistent for the duration of a planning run."""
    snapshot = policy or load_policy()
    token = _POLICY_SNAPSHOT.set(snapshot)
    try:
        yield snapshot
    finally:
        _POLICY_SNAPSHOT.reset(token)


def office() -> tuple:
    site = settings()["site"]
    return (site["lat"], site["lng"])


def day_demand(session, day, policy):
    """Returns (riders, wave_of), both keyed by (direction, token)."""
    riders, wave_of = {}, {}
    for direction in (PICKUP, DROP):
        demand, _excluded = demand_for(session, day, direction, policy)
        codes = [c for c in settings()["shifts"] if policy.cab_allowed(c, direction)]
        waves = build_waves(codes, direction, day, policy)
        for rider in demand:
            for wave_at, wave_codes in waves:
                if rider.shift_code in wave_codes:
                    riders[(direction, rider.token)] = rider
                    wave_of[(direction, rider.token)] = wave_at
    return riders, wave_of