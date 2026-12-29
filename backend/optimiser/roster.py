"""CP-SAT shift proposal that keeps skill coverage and groups neighbours."""
from collections import Counter
from dataclasses import dataclass

from ortools.sat.python import cp_model

from backend.settings import settings


@dataclass(frozen=True)
class Person:
    token: str
    area: str
    protected: bool
    skill: str
    current: str
    allowed: frozenset
    rider: bool


def propose(people: list, waves_of: dict, seats: int | None = None,
            seconds: int | None = None) -> dict:
    """waves_of: {shift code: [wave keys]}. Returns only changed {token: shift}."""
    config = settings()["solver"]["roster"]
    seats = config["seats"] if seats is None else seats
    seconds = config["seconds"] if seconds is None else seconds
    model = cp_model.CpModel()
    choice = {}
    for p in people:
        options = p.allowed if p.rider and p.allowed else {p.current}
        choice[p.token] = {s: model.NewBoolVar(f"{p.token}_{s}") for s in sorted(options)}
        model.AddExactlyOne(choice[p.token].values())

    cost = []
    required = Counter((p.current, p.skill) for p in people)
    for (shift, skill), minimum in required.items():
        short = model.NewIntVar(0, minimum, f"short_{shift}_{skill}")
        model.Add(sum(choice[p.token].get(shift, 0) for p in people
                      if p.skill == skill) + short >= minimum)
        cost.append(config["coverage_penalty"] * short)

    groups = {}
    for p in people:
        if not p.rider:
            continue
        for shift, var in choice[p.token].items():
            for wave in waves_of.get(shift, []):
                groups.setdefault((p.area, wave), []).append((p.protected, var))

    for index, (_key, members) in enumerate(groups.items()):
        cabs = model.NewIntVar(0, len(members), f"cabs_{index}")
        model.Add(seats * cabs >= sum(v for _, v in members))
        cost.append(config["cab_penalty"] * cabs)

        men = [v for protected, v in members if not protected]
        alone = model.NewBoolVar(f"alone_{index}")
        for protected, var in members:
            if protected:
                model.AddBoolOr([var.Not(), alone, *men])
        cost.append(config["protected_solo_penalty"] * alone)

    for p in people:
        if p.current in choice[p.token]:
            cost.append(config["move_penalty"] * (1 - choice[p.token][p.current]))

    model.Minimize(sum(cost))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.random_seed = config["seed"]
    if solver.Solve(model) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {}

    changes = {}
    for p in people:
        picked = next(s for s, v in choice[p.token].items() if solver.Value(v))
        if picked != p.current:
            changes[p.token] = picked
    return changes