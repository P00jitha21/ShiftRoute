"""One shared re-check of a published plan after any change that can affect it."""
import logging
from datetime import date as date_type

from sqlalchemy import select

from backend.db.models import PlanRun
from backend.db.session import SessionLocal
from backend.optimiser import repair

log = logging.getLogger("shiftroute.recheck")


def recheck_published_plan(day, actor: str) -> str:
    """Holds any trip made unsafe by the change and leaves a repair for approval."""
    from backend.api.alerts import raise_blocked_alerts

    with SessionLocal() as session:
        published = repair.published_run(session, day)
        if published is None:
            return "Your status will be used when the cab plan is made."
    try:
        result = repair.propose(day, "SYNC", "", actor)
        # Tell the desk now: held riders have no cab until a repair is approved.
        raise_blocked_alerts(result["run_id"])
    except Exception:
        log.exception("Re-check failed for %s", day)
        return "Saved, but the cab plan could not be re-checked. Call the transport desk now."
    return "The cab plan was re-checked. The transport desk will confirm any change."


def recheck_future_published_plans(actor: str, from_day=None) -> list[str]:
    """Re-check every published plan on or after `from_day` (default today).

    Used after fleet, employee or roster changes so unsafe future trips are
    held immediately instead of surfacing on the day.
    """
    from backend.domain import clock

    start = from_day or date_type.fromisoformat(clock.today())
    with SessionLocal() as session:
        days = sorted(set(session.scalars(select(PlanRun.service_date).where(
            PlanRun.service_date >= start,
            PlanRun.published_key.is_not(None)))))
    checked = []
    for day in days:
        recheck_published_plan(day, actor)
        checked.append(str(day))
    return checked
