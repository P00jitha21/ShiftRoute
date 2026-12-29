import ipaddress
import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def is_local_endpoint(endpoint: str) -> bool:
    """Classify local/private endpoints without DNS lookups or network access."""
    parsed = urlsplit(endpoint if "://" in endpoint else f"//{endpoint}")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return (host == "localhost"
                or host.endswith((".localhost", ".local", ".internal", ".lan",
                                  ".home.arpa", ".test")))
    return address.is_loopback or address.is_private or address.is_link_local


def _validate_settings(config: dict) -> None:
    required = ("site", "cabs", "escorts", "travel", "solver", "shifts")
    missing = [key for key in required if key not in config]
    if missing:
        raise ValueError(f"settings.yaml is missing sections: {', '.join(missing)}")
    if not config["cabs"]:
        raise ValueError("settings.yaml must configure at least one cab type")
    all_vehicle_ids = []
    for name, cab in config["cabs"].items():
        if not isinstance(cab.get("count"), int) or cab["count"] < 0:
            raise ValueError(f"Cab {name} must have a non-negative integer count")
        ids = cab.get("ids")
        if not isinstance(cab.get("seats"), int) or cab["seats"] < 1:
            raise ValueError(f"Cab {name} must have a positive integer seat count")
        if ids is not None:
            if not isinstance(ids, list) or not ids or len(ids) != cab.get("count"):
                raise ValueError(f"Cab {name} ids must match its configured count")
            if not all(isinstance(vehicle, str) and vehicle.strip() for vehicle in ids):
                raise ValueError(f"Cab {name} IDs must be non-empty strings")
            if len(set(ids)) != len(ids):
                raise ValueError(f"Cab {name} contains duplicate vehicle IDs")
            all_vehicle_ids.extend(ids)
    if len(all_vehicle_ids) != len(set(all_vehicle_ids)):
        raise ValueError("Cab vehicle IDs must be unique across cab types")
    if config["solver"].get("neighbor_source", "geo") not in {"geo", "neo4j"}:
        raise ValueError("solver.neighbor_source must be 'geo' or 'neo4j'")
    for section in ("routing", "graph"):
        remote_opt_in = config.get(section, {}).get("allow_remote_endpoint", False)
        if not isinstance(remote_opt_in, bool):
            raise ValueError(f"{section}.allow_remote_endpoint must be boolean")
    endpoint = config.get("routing", {}).get("osrm_endpoint", "")
    if not isinstance(endpoint, str) or (
            endpoint and not endpoint.startswith(("http://", "https://"))):
        raise ValueError("routing.osrm_endpoint must be an HTTP(S) URL or empty")
    for section, key in (("solver", "seconds"), ("solver", "neighbours"),
                         ("joint", "passes"), ("routing", "timeout_seconds"),
                         ("routing", "max_coordinates"), ("joint", "min_rest_hours"),
                         ("joint", "max_tries"), ("graph", "neighbors"),
                         ("graph", "radius_km"), ("graph", "timeout_seconds"),
                         ("repair", "urgent_window_min")):
        value = config.get(section, {}).get(key)
        if not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"{section}.{key} must be positive")
    for window in config["travel"].get("peak_windows", []) + \
            config["travel"].get("night_windows", []):
        if (len(window) != 2 or not all(isinstance(hour, int) for hour in window)
                or not (0 <= window[0] < window[1] <= 24)):
            raise ValueError("Travel windows must be increasing hour pairs within [0, 24]")
    account_limit = config.get("accounts", {}).get("employee_account_limit")
    if not isinstance(account_limit, int) or account_limit < 0:
        raise ValueError("accounts.employee_account_limit must be non-negative")
    for key in ("login_attempt_limit", "login_window_seconds",
                "login_lockout_seconds"):
        value = config.get("auth", {}).get(key, {
            "login_attempt_limit": 5,
            "login_window_seconds": 300,
            "login_lockout_seconds": 300,
        }[key])
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"auth.{key} must be a positive integer")


@lru_cache
def load_yaml(name: str) -> dict:
    with open(ROOT / "config" / name, encoding="utf-8") as fh:
        config = yaml.safe_load(fh)
    if name == "settings.yaml":
        _validate_settings(config)
    return config


def settings() -> dict:
    return load_yaml("settings.yaml")


def cab_ids(config: dict | None = None) -> dict[str, list[str]]:
    """Return configured vehicle identifiers, deriving legacy IDs when omitted."""
    config = config or settings()
    return {
        name: list(values.get("ids") or
                   [f"{name}-{number:02d}" for number in range(1, values["count"] + 1)])
        for name, values in config["cabs"].items()
    }


def database_url() -> str:
    return os.getenv("DATABASE_URL") or f"sqlite:///{ROOT / 'shiftroute.db'}"


def pii_key() -> bytes:
    key = os.getenv("PII_KEY")
    if not key:
        raise RuntimeError("PII_KEY is not set. See .env.example.")
    return key.encode()