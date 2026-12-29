import json
import logging
from functools import lru_cache
from datetime import datetime
from math import asin, cos, isfinite, radians, sin, sqrt
from urllib.error import URLError
from urllib.request import urlopen

from backend.geo import provider
from backend.settings import is_local_endpoint, settings

log = logging.getLogger("shiftroute.routing")
_OSRM_PAIR_CACHE: dict[
    tuple[str, tuple[float, float], tuple[float, float]], float] = {}
_OSRM_UNAVAILABLE: set[str] = set()
_OSRM_BLOCKED: set[str] = set()


def _remote_osrm_blocked(endpoint: str, routing: dict) -> bool:
    if is_local_endpoint(endpoint) or routing.get("allow_remote_endpoint", False):
        return False
    if endpoint not in _OSRM_BLOCKED:
        log.warning(
            "Remote OSRM endpoint blocked by default; using road-factor estimates. "
            "Set routing.allow_remote_endpoint=true to opt in.")
        _OSRM_BLOCKED.add(endpoint)
    return True


def _fallback_road_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    provider.record_source("estimate")
    lat1, lng1, lat2, lng2 = map(radians, (*a, *b))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371.0 * asin(sqrt(h)) * settings()["travel"]["road_factor"]


def _remember_matrix(endpoint: str, points, matrix) -> None:
    for row_index, origin in enumerate(points):
        for column_index, destination in enumerate(points):
            _OSRM_PAIR_CACHE[(endpoint, origin, destination)] = matrix[row_index][column_index]
    while len(_OSRM_PAIR_CACHE) > 50000:
        _OSRM_PAIR_CACHE.pop(next(iter(_OSRM_PAIR_CACHE)))


def road_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    cfg = settings()
    routing = cfg.get("routing", {})
    endpoint = routing.get("osrm_endpoint", "").strip()
    if not endpoint:
        return _fallback_road_km(a, b)
    if _remote_osrm_blocked(endpoint, routing):
        return _fallback_road_km(a, b)
    provider.record_source("osrm")
    origin = (float(a[0]), float(a[1]))
    destination = (float(b[0]), float(b[1]))
    if endpoint in _OSRM_UNAVAILABLE:
        return _fallback_road_km(origin, destination)
    cached = _OSRM_PAIR_CACHE.get((endpoint, origin, destination))
    if cached is not None:
        return cached
    try:
        matrix = _osrm_matrix(
            endpoint, (origin, destination),
            float(routing.get("timeout_seconds", 3)))
        _remember_matrix(endpoint, (origin, destination), matrix)
        return matrix[0][1]
    except (OSError, URLError, ValueError, TypeError, json.JSONDecodeError):
        _OSRM_UNAVAILABLE.add(endpoint)
        log.warning("OSRM routing unavailable; using road-factor estimates")
        return _fallback_road_km(origin, destination)


def _fallback_matrix(points: tuple[tuple[float, float], ...]) -> list[list[float]]:
    return [[_fallback_road_km(a, b) for b in points] for a in points]


@lru_cache(maxsize=32)
def _osrm_matrix(endpoint: str, points: tuple[tuple[float, float], ...],
                 timeout: float) -> tuple[tuple[float, ...], ...]:
    coordinates = ";".join(f"{lng},{lat}" for lat, lng in points)
    url = f"{endpoint.rstrip('/')}/table/v1/driving/{coordinates}?annotations=distance"
    with urlopen(url, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("code") != "Ok":
        raise ValueError("OSRM returned a non-Ok response")
    distances = payload.get("distances")
    if not isinstance(distances, list) or len(distances) != len(points):
        raise ValueError("OSRM returned an invalid distance matrix")
    converted = []
    for row in distances:
        if not isinstance(row, list) or len(row) != len(points):
            raise ValueError("OSRM returned an invalid distance matrix")
        converted_row = tuple(float(distance) / 1000 for distance in row)
        if any(not isfinite(distance) or distance < 0 for distance in converted_row):
            raise ValueError("OSRM returned an invalid distance")
        converted.append(converted_row)
    return tuple(converted)


def distance_matrix(points: list[tuple[float, float]]) -> list[list[float]]:
    """Return one road-distance matrix, using the configured provider.

    distance.source: neo4j | osrm | estimate (gap 4). With neo4j the matrix
    is read from the graph's NEAR pairs and missing pairs are computed and
    stored back; the graph fills with real road distances over time.
    """
    locations = tuple((float(lat), float(lng)) for lat, lng in points)
    if not locations:
        return []
    matrix, source = provider.fill_matrix(list(locations))
    if matrix is not None:
        return matrix
    cfg = settings()
    routing = cfg.get("routing", {})
    endpoint = routing.get("osrm_endpoint", "").strip()
    if not endpoint:
        return _fallback_matrix(locations)
    if _remote_osrm_blocked(endpoint, routing):
        return _fallback_matrix(locations)
    if endpoint in _OSRM_UNAVAILABLE:
        return _fallback_matrix(locations)
    if len(locations) > routing.get("max_coordinates", 100):
        log.warning("OSRM coordinate limit exceeded; using road-factor estimates")
        return _fallback_matrix(locations)
    provider.record_source("osrm")
    try:
        matrix = _osrm_matrix(endpoint, locations,
                              float(routing.get("timeout_seconds", 3)))
        _remember_matrix(endpoint, locations, matrix)
        return [list(row) for row in matrix]
    except (OSError, URLError, ValueError, TypeError, json.JSONDecodeError):
        _OSRM_UNAVAILABLE.add(endpoint)
        log.warning("OSRM routing unavailable; using road-factor estimates")
        return _fallback_matrix(locations)


def speed_kmph(at: datetime) -> float:
    speeds = settings()["travel"]["speed_kmph"]
    if any(start <= at.hour < end
           for start, end in settings()["travel"]["peak_windows"]):
        return speeds["peak"]
    if any(start <= at.hour < end
           for start, end in settings()["travel"]["night_windows"]):
        return speeds["night"]
    return speeds["day"]


def drive_min(km: float, at: datetime) -> float:
    return km / speed_kmph(at) * 60