"""Stale urgent tickets close once the rider has a live trip again."""
from datetime import date, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.alerts import resolve_cleared_alerts
from backend.api.assistant import Ticket
from backend.db.models import Base, PlanRun, Trip, TripRider

DAY = date(2027, 1, 4)


def _setup():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    Ticket.__table__.create(engine, checkfirst=True)
    return engine


def test_resolved_tickets_follow_a_live_trip(monkeypatch):
    engine = _setup()

    class Sessions:
        def __enter__(self):
            self.session = Session(engine)
            return self.session

        def __exit__(self, *_args):
            self.session.close()

    monkeypatch.setattr("backend.api.alerts.tickets_db", Sessions)
    with Session(engine) as session:
        run = PlanRun(service_date=DAY, run_type="REPAIR", status="PUBLISHED",
                      policy_hash="x", published_key="AMB|2027-01-04")
        session.add(run)
        session.flush()
        live = Trip(run_id=run.id, direction="DROP", cab_type="SEDAN",
                    vehicle_no="SEDAN-02", escorted=False, published=True,
                    planned_start=datetime(2027, 1, 4, 22),
                    planned_end=datetime(2027, 1, 4, 23),
                    loaded_km=5, cost=100)
        blocked = Trip(run_id=run.id, direction="PICKUP", cab_type="SEDAN",
                       vehicle_no="SEDAN-03", escorted=False, published=False,
                       planned_start=datetime(2027, 1, 4, 19),
                       planned_end=datetime(2027, 1, 4, 20),
                       loaded_km=5, cost=100)
        session.add_all([live, blocked])
        session.flush()
        session.add(TripRider(trip_id=live.id, token="EMP_0001", run_id=run.id,
                              direction="DROP", seq=1,
                              planned_at=datetime(2027, 1, 4, 22, 30)))
        session.add(TripRider(trip_id=blocked.id, token="EMP_0002", run_id=run.id,
                              direction="PICKUP", seq=1,
                              planned_at=datetime(2027, 1, 4, 19, 10)))
        session.add_all([
            Ticket(token="EMP_0001", subject=f"No cab: DROP {DAY}", priority="HIGH",
                   message="m", source="SYSTEM", status="OPEN"),
            Ticket(token="EMP_0002", subject=f"No cab: PICKUP {DAY}", priority="HIGH",
                   message="m", source="SYSTEM", status="OPEN"),
            # A user ticket that happens to use the same words must be kept.
            Ticket(token="EMP_0001", subject=f"No cab: DROP {DAY}", priority="NORMAL",
                   message="m", source="USER", status="OPEN"),
        ])
        session.commit()
        run_id = run.id

    closed = resolve_cleared_alerts(run_id)

    assert closed == 1
    with Session(engine) as session:
        by_source = {(t.token, t.source): t for t in session.query(Ticket)}
        system_placed = by_source[("EMP_0001", "SYSTEM")]
        system_still_blocked = by_source[("EMP_0002", "SYSTEM")]
        user_ticket = by_source[("EMP_0001", "USER")]
        assert system_placed.status == "RESOLVED"
        assert "live cab" in system_placed.reply
        assert system_still_blocked.status == "OPEN"
        assert user_ticket.status == "OPEN"
    engine.dispose()


def test_unknown_run_is_ignored(monkeypatch):
    engine = _setup()

    class Sessions:
        def __enter__(self):
            self.session = Session(engine)
            return self.session

        def __exit__(self, *_args):
            self.session.close()

    monkeypatch.setattr("backend.api.alerts.tickets_db", Sessions)
    assert resolve_cleared_alerts(424242) == 0
    engine.dispose()
