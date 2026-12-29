"""API smoke: boot the app with the demo data and drive the new endpoints."""
import json
import os
import subprocess
import sys
import time
from datetime import date

import httpx

os.environ.setdefault("DEMO_NOW", "2027-01-03T18:00")
os.environ.setdefault("DEMO_TODAY", "2027-01-04")

from backend.api.security import hash_password  # noqa: E402
from backend.api.store import UserAccount, create_api_tables  # noqa: E402
from backend.db.session import SessionLocal, init_db  # noqa: E402
from backend.domain import fleet  # noqa: E402
from backend.domain.clock import demo_day  # noqa: E402
from backend.ingest.loader import load_availability, load_employees, load_roster, read_table  # noqa: E402
from backend.settings import ROOT  # noqa: E402


def prepare() -> None:
    init_db(reset=True)
    fleet.ensure_fleet_tables()
    with SessionLocal.begin() as session:
        fleet.seed_fleet(session)
    with SessionLocal.begin() as session:
        for name, load in (("employees", load_employees), ("roster", load_roster),
                           ("availability", load_availability)):
            load(session, read_table(ROOT / "data" / f"{name}.csv"))
    create_api_tables()
    with SessionLocal.begin() as session:
        session.merge(UserAccount(username="admin", role="admin",
                                  password_hash=hash_password("smoke-pass")))


def main() -> None:
    prepare()
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.api.main:app", "--port", "8123"],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = "http://127.0.0.1:8123"
        for _ in range(60):
            try:
                httpx.get(base + "/web/config", timeout=2)
                break
            except httpx.HTTPError:
                time.sleep(0.5)
        with httpx.Client(base_url=base, timeout=120) as client:
            login = client.post("/auth/login", json={"username": "admin",
                                                     "password": "smoke-pass"})
            token = login.json()["access_token"]
            client.headers["Authorization"] = f"Bearer {token}"
            checks = {}

            # sessions: logout ends the token
            other = httpx.Client(base_url=base, timeout=30)
            second = other.post("/auth/login", json={"username": "admin",
                                                     "password": "smoke-pass"}).json()
            logout = other.post("/auth/logout",
                               headers={"Authorization": f"Bearer {second['access_token']}"})
            checks["logout"] = logout.json()["ended"] is True
            still = other.get("/admin/employees",
                             headers={"Authorization": f"Bearer {second['access_token']}"})
            checks["revoked_token_rejected"] = still.status_code == 401
            other.close()

            # admin fleet
            fleet_data = client.get("/admin/fleet").json()
            checks["fleet_vehicles"] = len(fleet_data["vehicles"]) == 24

            # employees list with decrypted fields
            employees = client.get("/admin/employees",
                                   params={"query": "EMP_0001"}).json()
            checks["employee_search"] = len(employees["employees"]) == 1
            checks["employee_name_visible_to_admin"] = bool(
                employees["employees"][0]["name"])

            # breakdown before any plan (gap 8)
            status = client.post("/admin/vehicles/SEDAN-02/status",
                                 json={"active": False,
                                       "service_date": str(date(2027, 1, 5))}).json()
            checks["breakdown_anytime"] = status["saved"] is True

            # plan job with stages
            job = client.post("/jobs", json={"kind": "PLAN",
                                            "service_date": demo_day()}).json()
            for _ in range(120):
                state = client.get(f"/jobs/{job['job_id']}").json()
                if state["status"] in ("DONE", "FAILED"):
                    break
                time.sleep(1)
            checks["plan_done"] = state["status"] == "DONE"
            run_id = state["result"]["run_id"]
            checks["plan_kpis"] = state["result"]["kpis"]["trips"] > 0

            plan = client.get(f"/plans/{run_id}").json()
            checks["trip_card_fields"] = all(
                {"cab_type", "escort", "start", "end", "stops", "km"} <= set(trip)
                for trip in plan["trips"])
            checks["riders_served_field"] = "riders_served_pct" in plan

            summary = client.get(f"/plans/{run_id}/summary").json()
            checks["plan_summary"] = "kpis" in summary

            # publish then dashboard
            client.post(f"/plans/{run_id}/publish")
            dash = client.get(f"/ops/dashboard?service_date={demo_day()}").json()
            checks["dashboard_published"] = dash["published"] is True
            checks["dashboard_kpis"] = dash["kpis"]["vehicles"] > 0

            # holidays admin
            client.post("/admin/holidays", json={
                "site": "", "team": "Ops", "service_date": str(date(2027, 1, 6)),
                "name": "Smoke holiday"})
            holidays = client.get("/admin/holidays").json()
            checks["holiday_added"] = len(holidays["holidays"]) == 1

            # shift requirements + WEEK job
            rows = [{"service_date": str(date(2027, 1, 11)), "shift_code": "US1",
                     "skill": "L2 Tech", "min_headcount": 8}]
            client.post("/admin/shift-requirements", json=rows)
            week = client.post("/jobs", json={"kind": "WEEK",
                                             "service_date": "2027-01-11"}).json()
            for _ in range(120):
                state = client.get(f"/jobs/{week['job_id']}").json()
                if state["status"] in ("DONE", "FAILED"):
                    break
                time.sleep(1)
            checks["week_done"] = state["status"] == "DONE"
            result = state["result"]
            checks["week_assignments"] = len(result["assignments"]) > 0

            # disruption + alerts resolution
            disruption = client.post("/disruptions", json={
                "service_date": demo_day(), "kind": "CAB_BREAKDOWN",
                "ref": "SEDAN-01"}).json()
            checks["disruption_recorded"] = "run_id" in disruption

        print(json.dumps(checks, indent=2))
        failures = [k for k, v in checks.items() if not v]
        print("FAILED:" if failures else "ALL CHECKS PASSED:", failures or "")
        sys.exit(1 if failures else 0)
    finally:
        server.terminate()


if __name__ == "__main__":
    main()
