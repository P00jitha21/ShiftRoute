"""Propose better shifts for a date; --apply saves them to the roster."""
import argparse
from datetime import date

from sqlalchemy import select

from backend.db.models import AuditLog, RosterAssignment
from backend.db.session import SessionLocal
from backend.domain.context import load_policy
from backend.optimiser.evaluate import snapshot
from backend.optimiser.joint import optimise


def main():
    parser = argparse.ArgumentParser()
    from backend.domain.clock import demo_day
    parser.add_argument("--date", type=date.fromisoformat,
                        default=date.fromisoformat(demo_day() or str(date.today())))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    policy = load_policy()

    with SessionLocal() as session:
        data = snapshot(session)
        before, after, changes = optimise(session, data, args.date, policy)

        print(f"{'KPI':<16}{'Current':>10}{'Joint':>10}")
        for name in before:
            print(f"{name:<16}{before[name]:>10}{after[name]:>10}")
        print(f"\nShift changes proposed: {len(changes)}")
        for token, shift in sorted(changes.items()):
            print(f"  {token} -> {shift}")

        if args.apply and changes:
            rows = session.scalars(select(RosterAssignment).where(
                RosterAssignment.service_date == args.date,
                RosterAssignment.token.in_(changes)))
            for row in rows:
                row.shift_code = changes[row.token]
            session.add(AuditLog(actor="cli-admin", action="ROSTER_APPLIED",
                                 detail=f"{args.date}: {len(changes)} changes"))
            session.commit()
            print("Roster saved.")


if __name__ == "__main__":
    main()