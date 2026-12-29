"""Distance provider: neo4j | osrm | estimate (gap 4).

The solver's distance matrix can come from the Neo4j graph's NEAR
relationships instead of recomputing haversine estimates in Python. When a
pair is missing from the graph it is computed (from OSRM when configured,
otherwise the road-factor estimate) and written back, so the graph fills up
with real road distances over time.
"""
import logging
from datetime import datetime

import h3

from backend.settings import settings

log = logging.getLogger("shiftroute.provider")

_SOURCES_USED: set[str] = set()


def used_distance_sources() -> list[str]:
    """Sources used so far, best first."""
    order = ["neo4j", "osrm", "estimate"]
    return sorted(_SOURCES_USED, key=lambda source: order.index(source))


def record_source(source: str) -> None:
    _SOURCES_USED.add(source)


def configured_source() -> str:
    return str(settings().get("distance", {}).get("source", "estimate"))


def _cell(point) -> str:
    return h3.latlng_to_cell(float(point[0]), float(point[1]),
                             int(settings()["h3_resolution"]))


def _compute_km(a, b) -> float:
    """One missing pair: OSRM when allowed, else the road-factor estimate."""
    from backend.geo import distance

    return distance.road_km(tuple(a), tuple(b))


def _office():
    from backend.domain.context import office

    return office()


def _duration_s(km: float) -> float:
    from backend.geo.distance import drive_min

    return round(drive_min(km, datetime.now()) * 60)


def _osrm_configured() -> bool:
    return bool(str(settings().get("routing", {}).get("osrm_endpoint", "")).strip())


def neo4j_matrix(points: list) -> list[list[float]]:
    """Road-distance matrix (km) backed by the graph's NEAR relationships.

    Reads the pairs the graph already knows, computes only the missing ones
    and stores them back; office pairs use the stored Cell office distance.
    """
    from backend.geo import graph

    with graph.connect() as driver:
        cells = [_cell(point) for point in points]
        office_cell = _cell(_office())
        known = graph.read_near_pairs(driver, cells)
        office_metres = {cell: graph.read_office_distance(driver, cell)
                         for cell in set(cells) if cell != office_cell}

        matrix = [[0.0] * len(points) for _ in points]
        missing_cell_pairs: list[tuple[str, str, float]] = []
        missing_office: list[tuple[str, float]] = []
        for i, a in enumerate(cells):
            for j, b in enumerate(cells):
                if i == j:
                    continue
                km = None
                if b == office_cell:
                    metres = office_metres.get(a)
                    if metres is not None:
                        km = metres / 1000
                    else:
                        km = _compute_km(points[i], points[j])
                        missing_office.append((a, km * 1000))
                else:
                    metres = known.get((a, b))
                    if metres is not None:
                        km = metres / 1000
                    else:
                        km = _compute_km(points[i], points[j])
                        missing_cell_pairs.append((a, b, km * 1000))
                matrix[i][j] = km

        if missing_office:
            for cell, metres in missing_office:
                graph.write_office_distance(driver, cell, metres,
                                            _duration_s(metres / 1000))
        if missing_cell_pairs:
            graph.write_near_pairs(driver, [
                {"a": a, "b": b, "road_m": round(metres),
                 "duration_s": _duration_s(metres / 1000),
                 "source": "osrm" if _osrm_configured() else "estimate"}
                for a, b, metres in missing_cell_pairs])
        record_source("neo4j")
        if missing_cell_pairs or missing_office:
            record_source("osrm" if _osrm_configured() else "estimate")
    return matrix


def fill_matrix(points: list):
    """Provider entry point used by distance_matrix.

    Returns (matrix, source) when the graph served the matrix, or
    (None, "estimate") so the caller falls back to its own osrm/estimate path.
    """
    if configured_source() != "neo4j":
        return None, "estimate"
    try:
        return neo4j_matrix(points), "neo4j"
    except Exception as error:  # graph down, disabled or remote-blocked
        log.warning("Neo4j distance provider unavailable (%s); using "
                    "road-factor estimates", error)
        record_source("estimate")
        return None, "estimate"
