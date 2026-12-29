"""System tickets for riders a plan cannot carry, and their resolution."""
import logging

from sqlalchemy import select

from backend.api.assistant import Ticket, tickets_db
from backend.db.models import PlanRun, Trip, TripRider, Unassigned
from backend.domain.context import day_demand, load_policy

log = logging.getLogger("shiftroute.alerts")


def raise_blocked_alerts(run_id: int) -> int:
    """Raises a HIGH system ticket for every rider a plan cannot carry."""
    with tickets_db() as session:
        day = session.get(PlanRun, run_id).service_date
        blocked = session.execute(
            select(TripRider.token, TripRider.direction)
            .join(Trip, Trip.id == TripRider.trip_id)
            .where(Trip.run_id == run_id, Trip.safety_verdict == "DISPATCH_BLOCKED")).all()
        blocked += session.execute(
            select(Unassigned.token, Unassigned.direction)
            .where(Unassigned.run_id == run_id)).all()
        # Someone who has just cancelled their ride needs no alert.
        riders, _waves = day_demand(session, day, load_policy())
        blocked = [(token, direction) for token, direction in blocked
                   if (direction, token) in riders]
        raised = 0
        for token, direction in blocked:
            subject = f"No cab: {direction} {day}"
            exists = session.scalars(select(Ticket.id).where(
                Ticket.token == token, Ticket.subject == subject,
                Ticket.source == "SYSTEM", Ticket.status == "OPEN")).first()
            if exists:
                continue
            session.add(Ticket(token=token, subject=subject, priority="HIGH",
                               source="SYSTEM",
                               message=f"Plan {run_id} has no dispatchable cab for this rider. "
                                       "Arrange safe transport and inform the employee."))
            session.flush()
            raised += 1
        session.commit()
    return raised


def _live_legs(session, run_id: int) -> set:
    """(token, direction) legs with a live, published trip in this run."""
    return set(session.execute(
        select(TripRider.token, TripRider.direction)
        .join(Trip, Trip.id == TripRider.trip_id)
        .where(Trip.run_id == run_id, Trip.published.is_(True))).all())


def resolve_cleared_alerts(run_id: int) -> int:
    """Close open system tickets whose rider now has a live trip.

    Called after a repair is applied and after a plan is published, so a
    rider who was held earlier and is placed again does not keep an urgent
    "No cab" ticket open. User-raised tickets are never touched: they are
    identified by the source column, not by their subject text.
    """
    with tickets_db() as session:
        run = session.get(PlanRun, run_id)
        if run is None:
            return 0
        day = run.service_date
        live = _live_legs(session, run_id)
        # The day may also have another published run (the one just approved).
        published = session.scalars(select(PlanRun).where(
            PlanRun.service_date == day, PlanRun.published_key.is_not(None))).all()
        for other in published:
            live |= _live_legs(session, other.id)

        open_system = session.scalars(select(Ticket).where(
            Ticket.source == "SYSTEM", Ticket.status == "OPEN")).all()
        closed = 0
        for ticket in open_system:
            # System tickets are raised by raise_blocked_alerts in the fixed
            # form "No cab: <PICKUP|DROP> <day>"; only that form is matched.
            parts = ticket.subject.rsplit(" ", 2)
            if len(parts) != 3 or parts[0] != "No cab:":
                continue
            direction, ticket_day = parts[1], parts[2]
            if ticket_day != str(day) or (ticket.token, direction) not in live:
                continue
            ticket.status = "RESOLVED"
            ticket.reply = ("Closed automatically: a live cab was found for this "
                            "rider in plan %s." % run_id)
            closed += 1
        if closed:
            session.commit()
        log.info("Resolved %d cleared system tickets for run %s", closed, run_id)
    return closed
