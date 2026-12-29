import argparse
from datetime import date

from backend.db.session import SessionLocal, init_db
from backend.domain import fleet
from backend.ingest.loader import (load_availability, load_employees, load_roster,
                                   read_table)
from backend.db.models import Holiday
from backend.settings import ROOT


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="drop all tables first")
    args = parser.parse_args()
    init_db(reset=args.reset)
    fleet.ensure_fleet_tables()
    with SessionLocal.begin() as session:
        fleet.seed_fleet(session)
    with SessionLocal.begin() as session:
        for name, load in (("employees", load_employees), ("roster", load_roster),
                           ("availability", load_availability)):
            report = load(session, read_table(ROOT / "data" / f"{name}.csv"))
            session.flush()
            print(name, "loaded:", report["loaded"], "rejected:", len(report["rejected"]))
            for issue in report["rejected"][:5] + report.get("warnings", []):
                print("   ", issue)
    holiday_path = ROOT / "data" / "holidays.csv"
    if holiday_path.exists():
        with SessionLocal.begin() as session:
            loaded = 0
            for row in read_table(holiday_path):
                session.add(Holiday(
                    service_date=date.fromisoformat(str(row["service_date"]).strip()),
                    name=str(row["name"]).strip(),
                    site=str(row.get("site", "")).strip(),
                    team=str(row.get("team", "")).strip()))
                loaded += 1
            print("holidays loaded:", loaded)


if __name__ == "__main__":
    main()