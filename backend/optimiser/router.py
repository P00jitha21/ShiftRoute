from dataclasses import dataclass
from datetime import datetime
from itertools import combinations, permutations

from ortools.sat.python import cp_model

from backend.domain.policy import PICKUP, Policy
from backend.geo.distance import distance_matrix, speed_kmph
from backend.geo.graph import planning_neighbors
from backend.settings import settings


@dataclass(frozen=True)
class CabType:
    name: str
    seats: int
    count: int
    per_trip: float
    per_km: float


@dataclass(frozen=True)
class Route:
    tokens: tuple[str, ...]
    ride_min: tuple[float, ...]   # per rider, in stop order
    cab_type: str
    escorted: bool
    km: float
    cost: float


def is_safe(protected: list[bool], direction: str, escorted: bool,
            edge_rule: bool = True, order_rule: bool = True) -> bool:
    """The two flags are policy.yaml no_first_or_last and women_before_men."""
    if direction != PICKUP and order_rule and any(
            later and not earlier for earlier, later in zip(protected, protected[1:])):
        return False
    exposed = protected[0] if direction == PICKUP else protected[-1]
    return escorted or not (edge_rule and exposed)


def _ride_minutes(order, dist, direction, speed, stop_min) -> list[float]:
    path = [*order, 0] if direction == PICKUP else [0, *order]
    legs = [dist[a][b] / speed * 60 for a, b in zip(path, path[1:])]
    n = len(order)
    if direction == PICKUP:
        return [sum(legs[i:]) + stop_min * (n - 1 - i) for i in range(n)]
    return [sum(legs[: i + 1]) + stop_min * i for i in range(n)]


def _candidates(riders, dist, max_load, neighbours, protected_neighbors,
                graph_neighbors: dict[str, list[str]] | None = None) -> set[frozenset]:
    ids = range(1, len(riders) + 1)
    subsets: set[frozenset] = set()
    for i in ids:
        near = sorted((j for j in ids if j != i), key=lambda j: dist[i][j])
        token = riders[i - 1].token
        preferred = (graph_neighbors or {}).get(token)
        if preferred:
            indices = {r.token: index for index, r in enumerate(riders, start=1)}
            pool = {indices[t] for t in preferred[:neighbours] if t in indices and indices[t] != i}
            if not pool:
                pool = set(near[:neighbours])
        else:
            pool = set(near[:neighbours])
        if riders[i - 1].protected:
            pool |= set([j for j in near if not riders[j - 1].protected][:protected_neighbors])
        for size in range(min(max_load, len(pool) + 1)):
            for combo in combinations(sorted(pool), size):
                subsets.add(frozenset((i, *combo)))
    return subsets


def build_routes(riders, direction: str, wave_at: datetime, office, cab_types,
                 max_ride_min: float, policy: Policy | None = None) -> list[Route]:
    cfg, policy = settings(), policy or Policy()
    edge = policy.value("no_first_or_last")
    order_rule = policy.value("women_before_men")
    stop_min, escort_fee = cfg["travel"]["stop_min"], cfg["escorts"]["per_trip"]
    speed = speed_kmph(wave_at)
    points = [office] + [(r.lat, r.lng) for r in riders]
    dist = distance_matrix(points)
    max_load = max(c.seats for c in cab_types)
    graph_neighbors = planning_neighbors([r.token for r in riders])

    routes: list[Route] = []
    candidates = _candidates(riders, dist, max_load, cfg["solver"]["neighbours"],
                              cfg["solver"]["protected_neighbor_count"], graph_neighbors)
    for subset in sorted(candidates, key=lambda group: (len(group), tuple(sorted(group)))):
        best: dict[bool, tuple] = {}
        for order in permutations(sorted(subset)):
            path = [*order, 0] if direction == PICKUP else [0, *order]
            km = sum(dist[a][b] for a, b in zip(path, path[1:]))
            flags = [riders[i - 1].protected for i in order]
            rides = None
            for escorted in (False, True):
                if escorted in best and km >= best[escorted][0]:
                    continue
                if not is_safe(flags, direction, escorted, edge, order_rule):
                    continue
                rides = rides or _ride_minutes(order, dist, direction, speed, stop_min)
                if max(rides) <= max_ride_min:
                    best[escorted] = (km, order, rides)
        for escorted, (km, order, rides) in best.items():
            for cab in cab_types:
                if len(order) + int(escorted) > cab.seats:
                    continue
                cost = cab.per_trip + cab.per_km * km + (escort_fee if escorted else 0)
                routes.append(Route(
                    tuple(riders[i - 1].token for i in order), tuple(rides),
                    cab.name, escorted, km, cost))
    return routes


def _select(riders, routes, cab_types, escorts: int) -> tuple[list[Route], list[str]]:
    model = cp_model.CpModel()
    use = [model.new_bool_var(f"r{i}") for i in range(len(routes))]
    out = {r.token: model.new_bool_var(f"u{r.token}") for r in riders}
    covering: dict[str, list] = {r.token: [] for r in riders}
    for var, route in zip(use, routes):
        for token in route.tokens:
            covering[token].append(var)
    for token, variables in covering.items():
        model.add(sum(variables) + out[token] == 1)
    for cab in cab_types:
        model.add(sum(v for v, r in zip(use, routes) if r.cab_type == cab.name) <= cab.count)
    model.add(sum(v for v, r in zip(use, routes) if r.escorted) <= escorts)
    model.minimize(sum(round(r.cost) * v for v, r in zip(use, routes))
                   + settings()["solver"]["unplaced_penalty"] * sum(out.values()))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = settings()["solver"]["seconds"]
    solver.parameters.random_seed = settings()["solver"]["seed"]
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return [], [r.token for r in riders]
    chosen = [r for v, r in zip(use, routes) if solver.value(v)]
    return chosen, [t for t, v in out.items() if solver.value(v)]


def solve_wave(riders, direction, wave_at, office, cab_types, escorts,
               max_ride_min, policy: Policy | None = None) -> tuple[list[Route], dict[str, str]]:
    if not riders:
        return [], {}
    routes = build_routes(riders, direction, wave_at, office, cab_types, max_ride_min, policy)
    chosen, left = _select(riders, routes, cab_types, escorts)
    reasons: dict[str, str] = {}
    if left:
        _, left_with_escorts = _select(riders, routes, cab_types, len(riders))
        reachable = {t for r in routes for t in r.tokens}
        for token in left:
            if token not in reachable:
                reasons[token] = "RIDE_TOO_LONG"
            elif token not in left_with_escorts:
                reasons[token] = "DISPATCH_BLOCKED_NO_ESCORT"
            else:
                reasons[token] = "NO_CAB"
    return chosen, reasons