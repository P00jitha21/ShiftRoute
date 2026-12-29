"""Proximity graph built from tokens and H3 cells only."""
import logging
import os
from datetime import datetime

import h3
from dotenv import load_dotenv
from neo4j import GraphDatabase

from backend.domain.context import office
from backend.geo.distance import drive_min, road_km
from backend.settings import ROOT, is_local_endpoint, settings

log = logging.getLogger("shiftroute.graph")
_NEO4J_UNAVAILABLE = False


class RemoteNeo4jDisabled(RuntimeError):
    """Raised when a configured remote graph is not explicitly trusted."""


def connect():
    load_dotenv(ROOT / ".env")
    uri = os.getenv("NEO4J_URI", "neo4j://127.0.0.1:7687")
    graph_cfg = settings().get("graph", {})
    if (not is_local_endpoint(uri)
            and not graph_cfg.get("allow_remote_endpoint", False)):
        raise RemoteNeo4jDisabled(
            "Remote Neo4j is disabled by default; set "
            "graph.allow_remote_endpoint=true to opt in.")
    timeout_seconds = float(graph_cfg.get("timeout_seconds", 2))
    return GraphDatabase.driver(
        uri,
        auth=(os.getenv("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]),
        connection_timeout=timeout_seconds,
        # Keep retries bounded by the same budget so a down graph cannot hang
        # the planner for a minute (gap 4).
        max_transaction_retry_time=timeout_seconds)


def rebuild(driver, employees, keep: int | None = None,
            radius_km: float | None = None):
    """employees: [{'token', 'cell', 'area'}]. Replaces the whole graph content."""
    graph_cfg = settings().get("graph", {})
    keep = graph_cfg.get("neighbors", 7) if keep is None else keep
    radius_km = graph_cfg.get("radius_km", 8.0) if radius_km is None else radius_km
    centres = {e["cell"]: h3.cell_to_latlng(e["cell"]) for e in employees}
    cells = []
    for cell, point in centres.items():
        office_km = road_km(point, office())
        cells.append({
            "cell": cell,
            "office_m": round(office_km * 1000),
            "office_duration_s": round(drive_min(office_km, datetime.now()) * 60),
        })
    near = []
    for cell, point in centres.items():
        distances = sorted((road_km(point, q), other)
                           for other, q in centres.items() if other != cell)
        for km, other in distances[:keep]:
            if km <= radius_km:
                near.append({"a": cell, "b": other, "road_m": round(km * 1000),
                             "duration_s": round(drive_min(km, datetime.now()) * 60)})

    driver.execute_query(
        "CREATE CONSTRAINT emp_id IF NOT EXISTS FOR (e:Employee) REQUIRE e.emp_id IS UNIQUE")
    driver.execute_query(
        "CREATE CONSTRAINT cell_id IF NOT EXISTS FOR (c:Cell) REQUIRE c.cell IS UNIQUE")

    def write(tx):
        tx.run("MATCH (n) WHERE n:Employee OR n:Cell DETACH DELETE n")
        tx.run("UNWIND $rows AS r CREATE (:Cell {cell: r.cell, office_m: r.office_m, "
               "office_duration_s: r.office_duration_s})", rows=cells)
        tx.run("UNWIND $rows AS r MATCH (c:Cell {cell: r.cell}) "
               "CREATE (:Employee {emp_id: r.token})-[:LIVES_IN {area: r.area}]->(c)",
               rows=employees)
        tx.run("UNWIND $rows AS r MATCH (a:Cell {cell: r.a}), (b:Cell {cell: r.b}) "
               "CREATE (a)-[:NEAR {road_m: r.road_m, duration_s: r.duration_s, "
               "computed_at: r.computed_at, source: r.source}]->(b)",
               rows=[{**row, "computed_at": datetime.now().isoformat(),
                      "source": "estimate"} for row in near])

    with driver.session() as session:
        session.execute_write(write)
    return len(cells), len(near)


def nearby_colleagues(driver, token: str, limit: int | None = None) -> list:
    limit = (settings().get("graph", {}).get("neighbors", 7)
             if limit is None else limit)
    records, _summary, _keys = driver.execute_query(
        """
        MATCH (me:Employee {emp_id: $token})-[:LIVES_IN]->(home:Cell)
        MATCH (other:Employee)-[:LIVES_IN]->(c:Cell)
        WHERE other <> me
        OPTIONAL MATCH (home)-[n:NEAR]->(c)
        WITH other, CASE WHEN c = home THEN 0 ELSE n.road_m END AS road_m
        WHERE road_m IS NOT NULL
        RETURN other.emp_id AS token, road_m
        ORDER BY road_m, token LIMIT $limit
        """, token=token, limit=limit)
    return [record.data() for record in records]


def read_near_pairs(driver, cells: list[str]) -> dict:
    """Read NEAR distances (metres) between the given cells, both ways.

    Returns {(a, b): road_m} for every directed pair the graph already knows.
    """
    records, _summary, _keys = driver.execute_query(
        """
        UNWIND $pairs AS pair
        MATCH (a:Cell {cell: pair.a})-[n:NEAR]->(b:Cell {cell: pair.b})
        RETURN pair.a AS a, pair.b AS b, n.road_m AS road_m
        """, pairs=[{"a": a, "b": b} for a in cells for b in cells if a != b])
    return {(row["a"], row["b"]): float(row["road_m"]) for row in records}


def read_office_distance(driver, cell: str) -> float | None:
    """Distance in metres from a cell's centre to the office, if stored."""
    records, _summary, _keys = driver.execute_query(
        "MATCH (c:Cell {cell: $cell}) RETURN c.office_m AS office_m", cell=cell)
    for record in records:
        value = record.get("office_m")
        return float(value) if value is not None else None
    return None


def write_near_pairs(driver, rows: list[dict]) -> int:
    """Store computed NEAR pairs: {a, b, road_m, duration_s, source}."""
    if not rows:
        return 0
    stamp = datetime.now().isoformat()
    driver.execute_query(
        """
        UNWIND $rows AS r
        MATCH (a:Cell {cell: r.a}), (b:Cell {cell: r.b})
        MERGE (a)-[n:NEAR]->(b)
        SET n.road_m = r.road_m, n.duration_s = r.duration_s,
            n.computed_at = $stamp, n.source = r.source
        """, rows=rows, stamp=stamp)
    return len(rows)


def write_office_distance(driver, cell: str, road_m: float, duration_s: float) -> None:
    driver.execute_query(
        """
        MERGE (c:Cell {cell: $cell})
        SET c.office_m = $road_m, c.office_duration_s = $duration_s
        """, cell=cell, road_m=round(road_m), duration_s=round(duration_s))


def planning_neighbors(tokens: list[str]) -> dict[str, list[str]]:
    """Load selected Neo4j neighbors for solver use; return empty on service failure."""
    global _NEO4J_UNAVAILABLE
    if settings()["solver"].get("neighbor_source", "geo") != "neo4j" or not tokens:
        return {}
    if _NEO4J_UNAVAILABLE:
        return {}
    try:
        with connect() as driver:
            records, _summary, _keys = driver.execute_query(
                """
                MATCH (me:Employee)-[:LIVES_IN]->(home:Cell)
                WHERE me.emp_id IN $tokens
                MATCH (other:Employee)-[:LIVES_IN]->(cell:Cell)
                WHERE other <> me
                OPTIONAL MATCH (home)-[near:NEAR]->(cell)
                WITH me, other, CASE WHEN cell = home THEN 0
                                     ELSE near.road_m END AS road_m
                WHERE road_m IS NOT NULL
                RETURN me.emp_id AS token, other.emp_id AS neighbor, road_m
                ORDER BY token, road_m, neighbor
                """,
                tokens=tokens)
        limit = int(settings().get("graph", {}).get("neighbors", 7))
        neighbors: dict[str, list[str]] = {}
        for record in records:
            row = record.data()
            adjacent = neighbors.setdefault(row["token"], [])
            if len(adjacent) < limit:
                adjacent.append(row["neighbor"])
        return neighbors
    except RemoteNeo4jDisabled:
        _NEO4J_UNAVAILABLE = True
        log.warning(
            "Remote Neo4j blocked by default; using geographic nearest neighbors. "
            "Set graph.allow_remote_endpoint=true to opt in.")
        return {}
    except Exception:
        _NEO4J_UNAVAILABLE = True
        log.warning("Neo4j proximity unavailable; using geographic nearest neighbors")
        return {}
