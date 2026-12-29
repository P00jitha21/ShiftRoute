"""End-to-end smoke run on the demo data: load, plan, compare, repair, week.

Run with: env -u DATABASE_URL PII_KEY=<key> API_SECRET=<key> python scripts/smoke_all.py
"""
import os

os.environ.setdefault("DEMO_NOW", "2027-01-03T18:00")
os.environ.setdefault("DEMO_TODAY", "2027-01-04")

from datetime import date  # noqa: E402

from sqlalchemy import select  # noqa: E402

from backend.db.models import Employee, PlanRun, RunKpi, Trip  # noqa: E402
from backend.db.session import SessionLocal, init_db  # noqa: E402
from backend.domain import fleet  # noqa: E402
from backend.domain.clock import demo_day  # noqa: E402
from backend.domain.context import load_policy, policy_snapshot  # noqa: E402
from backend.optimiser.planner import plan_day  # noqa: E402
from backend.safety.checker import check_run, publish  # noqa: E402
from backend.settings import ROOT  # noqa: E402


def main():
    day = date.fromisoformat(demo_day())
    print("derived demo day:", day)

    init_db(reset=True)
    fleet.ensure_fleet_tables()
    from backend.ingest.loader import load_availability, load_employees, load_roster, read_table

    with SessionLocal.begin() as session:
        fleet.seed_fleet(session)
    with SessionLocal.begin() as session:
        for name, load in (("employees", load_employees), ("roster", load_roster),
                           ("availability", load_availability)):
            report = load(session, read_table(ROOT / "data" / f"{name}.csv"))
            print(name, "loaded:", report["loaded"], "rejected:", len(report["rejected"]))

    policy = load_policy()
    with policy_snapshot(policy), SessionLocal.begin() as session:
        run = plan_day(session, day, policy=policy)
        session.flush()
        check_run(session, run.id)
        run_id = run.id
    print("plan run", run_id)
    with SessionLocal() as session:
        run = session.get(PlanRun, run_id)
        print("plan run", run.id, "distance_source:", run.distance_source)
        trips = session.scalars(select(Trip).where(Trip.run_id == run.id)).all()
        total = sum(t.cost for t in trips)
        km = sum(t.loaded_km + t.empty_km for t in trips)
        print(f"trips={len(trips)} cabs={len({t.vehicle_no for t in trips})} "
              f"escort_trips={sum(t.escorted for t in trips)} km={km:.1f} cost=Rs.{total:,.0f}")
        last_drops = [t for t in trips if t.direction == "DROP"]
        print("drop trips:", len(last_drops),
              "return legs costed (empty_km>0 on some):",
              sum(1 for t in trips if t.empty_km > 0))
    with SessionLocal() as session:
        publish(session, run_id, "smoke")

    # comparison
    from backend.optimiser.evaluate import snapshot
    from backend.optimiser.joint import optimise

    with SessionLocal() as session:
        data = snapshot(session)
        before, after, changes = optimise(session, data, day, policy)
    print("compare: before cost", before["total_cost"], "riders", before["riders_carried"],
          "cost_per_rider", before.get("cost_per_rider"))
    print("compare: after cost", after["total_cost"], "riders", after["riders_carried"],
          "changes", len(changes))

    # weekly roster with requirements
    from backend.db.models import ShiftRequirement

    with SessionLocal.begin() as session:
        counts = session.execute(select(Employee.eligible_shifts)).scalars().all()
        for row in counts[:5]:
            print("eligible:", row)
    with SessionLocal.begin() as session:
        people = session.scalars(select(Employee)).all()
        per_day = max(1, len(people) // 7)
        for offset in range(7):
            for shift in ("GEN", "US1"):
                session.add(ShiftRequirement(
                    service_date=day.toordinal() and date.fromordinal(day.toordinal() + offset),
                    shift_code=shift, skill=people[0].primary_skill,
                    min_headcount=per_day))
    from backend.optimiser.weekly import build_week

    with SessionLocal() as session:
        result = build_week(session, day, policy)
    print("week:", len(result["assignments"]), "assignments,",
          result["changes_from_current"], "changes, shortfalls:",
          result["shortfalls"][:3])

    # breakdown repair + stale tickets
    from backend.api.alerts import raise_blocked_alerts, resolve_cleared_alerts
    from backend.optimiser.repair import propose

    result = propose(day, "CAB_BREAKDOWN", "SEDAN-01", "smoke")
    print("repair applied:", result["applied"], "blocked:", result["blocked_trips"],
          "unplaced:", result["unplaced"][:3])
    cleared = resolve_cleared_alerts(result["run_id"])
    print("cleared system tickets:", cleared)

    with SessionLocal() as session:
        saved = session.scalars(select(RunKpi)).all()
        print("saved run kpis:", len(saved))
        runs = session.scalars(select(PlanRun)).all()
        print("runs:", [(r.id, r.run_type, r.status) for r in runs])


if __name__ == "__main__":
    main()
