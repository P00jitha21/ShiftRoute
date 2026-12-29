import argparse
from datetime import date

from sqlalchemy import select

from backend.db.models import Trip, TripRider, Unassigned
from backend.db.session import SessionLocal
from backend.domain.context import load_policy, policy_snapshot
from backend.optimiser.planner import plan_day
from backend.safety.checker import check_run, publish
from backend.domain.clock import demo_day


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=demo_day(),
                        type=date.fromisoformat)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()

    policy = load_policy()
    with policy_snapshot(policy), SessionLocal.begin() as session:
        run = plan_day(session, args.date, policy=policy)
        session.flush()
        check_run(session, run.id)
        session.flush()
        trips = list(session.scalars(
            select(Trip).where(Trip.run_id == run.id).order_by(Trip.planned_start)))
        for t in trips:
            stops = session.scalars(select(TripRider).where(TripRider.trip_id == t.id)
                                    .order_by(TripRider.seq))
            path = " > ".join(f"{s.token}@{s.planned_at:%H:%M}" for s in stops)
            print(f"{t.direction:6} {t.planned_start:%H:%M} {t.vehicle_no} "
                  f"{t.escort_no or '-':6} {t.safety_verdict:17} {path}")
        for u in session.scalars(select(Unassigned).where(Unassigned.run_id == run.id)):
            print("NOT PLACED", u.token, u.direction, u.reason)
        print(f"Run {run.id}: trips={len(trips)} "
              f"cabs={len({t.vehicle_no for t in trips if t.vehicle_no})} "
              f"escort_trips={sum(t.escorted for t in trips)} "
              f"km={sum(t.loaded_km + t.empty_km for t in trips):.0f} "
              f"cost=Rs.{sum(t.cost for t in trips):,.0f} (sample rates)")

    if args.publish:
        with SessionLocal() as session:
            print(publish(session, run.id, actor="cli-admin"))


if __name__ == "__main__":
    main()