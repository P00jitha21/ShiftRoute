"""Manual method versus optimised cabs, on the same roster."""
import argparse
import csv
from datetime import date

from sqlalchemy import select

from backend.db.models import Employee
from backend.db.session import SessionLocal
from backend.domain.context import day_demand, load_policy, office
from backend.domain.kpi import summarise
from backend.optimiser.baseline import manual_trips
from backend.optimiser.evaluate import evaluate, snapshot
from backend.settings import ROOT, settings


def main():
    parser = argparse.ArgumentParser()
    from backend.domain.clock import demo_day
    parser.add_argument("--date", type=date.fromisoformat,
                        default=date.fromisoformat(demo_day() or str(date.today())))
    day = parser.parse_args().date
    policy = load_policy()

    with SessionLocal() as session:
        data = snapshot(session)
        riders, wave_of = day_demand(session, day, policy)
        areas = {e.token: e.area for e in session.scalars(select(Employee))}

    waves = {}
    for (direction, token), rider in riders.items():
        waves.setdefault((direction, wave_of[(direction, token)]), []).append(rider)

    manual = []
    for (direction, wave_at), group in sorted(waves.items()):
        manual += manual_trips(group, direction, wave_at, areas, office(),
                               settings()["cabs"], policy.value("max_ride_min"))

    before = summarise(manual, policy)
    after, _trips, _unplaced = evaluate(data, day, policy)

    rows = [(k, before[k], after[k]) for k in before]
    print(f"{'KPI':<16}{'Manual':>10}{'Optimised':>12}")
    for name, old, new in rows:
        print(f"{name:<16}{old:>10}{new:>12}")

    with open(ROOT / "data" / "comparison.csv", "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["kpi", "manual", "optimised"])
        writer.writerows(rows)
    print("Saved data/comparison.csv")


if __name__ == "__main__":
    main()