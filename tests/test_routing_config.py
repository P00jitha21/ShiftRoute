import pytest

from backend.geo import distance
from backend.geo import graph
from backend.settings import cab_ids, is_local_endpoint, settings


@pytest.mark.parametrize("endpoint", [
    "http://localhost:5000", "http://127.0.0.1:5000",
    "http://192.168.1.20:5000", "neo4j://graph.local:7687",
])
def test_local_self_hosted_endpoint_classification(endpoint):
    assert is_local_endpoint(endpoint)


@pytest.mark.parametrize("endpoint", [
    "https://router.project-osrm.org", "neo4j+s://graph.example.com:7687",
    "https://8.8.8.8",
])
def test_public_endpoint_classification(endpoint):
    assert not is_local_endpoint(endpoint)


def test_unset_osrm_endpoint_uses_explicit_distance_fallback(monkeypatch):
    config = {"routing": {"osrm_endpoint": ""}, "travel": {"road_factor": 1.32}}
    monkeypatch.setattr(distance, "settings", lambda: config)
    monkeypatch.setattr(
        distance, "_osrm_matrix",
        lambda *_args: pytest.fail("OSRM must not be called without an endpoint"))

    matrix = distance.distance_matrix([(13.1, 80.1), (13.2, 80.2)])

    assert matrix[0][1] == pytest.approx(distance.road_km((13.1, 80.1), (13.2, 80.2)))
    assert matrix[0][1] == pytest.approx(matrix[1][0])


def test_configured_osrm_distances_are_used(monkeypatch):
    monkeypatch.setattr(distance, "settings", lambda: {
        "routing": {"osrm_endpoint": "https://routing.example",
                    "allow_remote_endpoint": True, "timeout_seconds": 1,
                    "max_coordinates": 10},
        "travel": {"road_factor": 1.32},
    })
    monkeypatch.setattr(distance, "_osrm_matrix", lambda *_args: ((0, 3.25), (3.25, 0)))

    assert distance.distance_matrix([(13.1, 80.1), (13.2, 80.2)])[0][1] == 3.25


def test_remote_osrm_is_blocked_without_opt_in(monkeypatch, caplog):
    monkeypatch.setattr(distance, "_OSRM_BLOCKED", set())
    monkeypatch.setattr(distance, "settings", lambda: {
        "routing": {"osrm_endpoint": "https://routing.example",
                    "allow_remote_endpoint": False, "timeout_seconds": 1,
                    "max_coordinates": 10},
        "travel": {"road_factor": 1.32},
    })
    monkeypatch.setattr(
        distance, "_osrm_matrix",
        lambda *_args: pytest.fail("A remote OSRM endpoint must not receive coordinates"))

    matrix = distance.distance_matrix([(13.1, 80.1), (13.2, 80.2)])

    assert matrix[0][1] == pytest.approx(distance.road_km((13.1, 80.1), (13.2, 80.2)))
    assert "blocked by default" in caplog.text


def test_local_osrm_is_allowed_without_remote_opt_in(monkeypatch):
    monkeypatch.setattr(distance, "settings", lambda: {
        "routing": {"osrm_endpoint": "http://127.0.0.1:5000",
                    "allow_remote_endpoint": False, "timeout_seconds": 1,
                    "max_coordinates": 10},
        "travel": {"road_factor": 1.32},
    })
    monkeypatch.setattr(distance, "_osrm_matrix", lambda *_args: ((0, 2.5), (2.5, 0)))

    assert distance.distance_matrix([(13.1, 80.1), (13.2, 80.2)])[0][1] == 2.5


def test_vehicle_ids_and_demo_day_are_configured():
    ids = cab_ids()

    assert ids["SEDAN"][0] == "SEDAN-01"
    assert len(ids["MUV"]) == settings()["cabs"]["MUV"]["count"]
    # The demo day is no longer a fixed date in settings: it is derived from
    # the loaded roster data (or pinned with DEMO_TODAY/DEMO_NOW).
    demo_cfg = settings().get("demo", {})
    assert demo_cfg.get("service_date_source") == "data"
    assert "service_date" not in demo_cfg
    assert settings()["routing"]["allow_remote_endpoint"] is False
    assert settings()["graph"]["allow_remote_endpoint"] is False


def test_selected_neo4j_neighbors_fall_back_when_service_is_unavailable(monkeypatch):
    monkeypatch.setattr(graph, "_NEO4J_UNAVAILABLE", False)
    monkeypatch.setattr(graph, "settings", lambda: {
        "solver": {"neighbor_source": "neo4j"}, "graph": {"neighbors": 3},
    })
    monkeypatch.setattr(graph, "connect", lambda: (_ for _ in ()).throw(OSError("offline")))

    assert graph.planning_neighbors(["E1", "E2"]) == {}


def test_remote_neo4j_is_blocked_before_driver_creation(monkeypatch):
    monkeypatch.setattr(graph, "load_dotenv", lambda *_args: None)
    monkeypatch.setattr(graph, "settings", lambda: {
        "graph": {"allow_remote_endpoint": False, "timeout_seconds": 1},
    })
    monkeypatch.setenv("NEO4J_URI", "neo4j+s://graph.example.com")
    monkeypatch.setenv("NEO4J_PASSWORD", "test-only")
    monkeypatch.setattr(
        graph.GraphDatabase, "driver",
        lambda *_args, **_kwargs: pytest.fail("Remote Neo4j must not be contacted"))

    with pytest.raises(graph.RemoteNeo4jDisabled, match="disabled by default"):
        graph.connect()


def test_local_neo4j_is_allowed_without_remote_opt_in(monkeypatch):
    marker = object()
    monkeypatch.setattr(graph, "load_dotenv", lambda *_args: None)
    monkeypatch.setattr(graph, "settings", lambda: {
        "graph": {"allow_remote_endpoint": False, "timeout_seconds": 1},
    })
    monkeypatch.setenv("NEO4J_URI", "neo4j://127.0.0.1:7687")
    monkeypatch.setenv("NEO4J_PASSWORD", "test-only")
    monkeypatch.setattr(graph.GraphDatabase, "driver",
                        lambda *_args, **_kwargs: marker)

    assert graph.connect() is marker


def test_remote_neo4j_requires_and_accepts_explicit_opt_in(monkeypatch):
    marker = object()
    monkeypatch.setattr(graph, "load_dotenv", lambda *_args: None)
    monkeypatch.setattr(graph, "settings", lambda: {
        "graph": {"allow_remote_endpoint": True, "timeout_seconds": 1},
    })
    monkeypatch.setenv("NEO4J_URI", "neo4j+s://graph.example.com")
    monkeypatch.setenv("NEO4J_PASSWORD", "test-only")
    monkeypatch.setattr(graph.GraphDatabase, "driver",
                        lambda *_args, **_kwargs: marker)

    assert graph.connect() is marker
