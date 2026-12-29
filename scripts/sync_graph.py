"""Copy tokens and neighbourhood cells from the database into Neo4j."""
from sqlalchemy import select

from backend.db.models import Employee
from backend.db.session import SessionLocal
from backend.geo.graph import connect, nearby_colleagues, rebuild


def main():
    with SessionLocal() as session:
        employees = [{"token": e.token, "cell": e.h3_cell, "area": e.area}
                     for e in session.scalars(select(Employee)) if e.h3_cell]
    if not employees:
        raise SystemExit("No employees found. Run scripts.load_data first.")

    with connect() as driver:
        cells, links = rebuild(driver, employees)
        print(f"Loaded {len(employees)} employees, {cells} cells, {links} NEAR links")
        sample = employees[0]["token"]
        print(f"Nearest to {sample}: {nearby_colleagues(driver, sample)}")


if __name__ == "__main__":
    main()