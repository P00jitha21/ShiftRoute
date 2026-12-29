from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import (Availability, Employee, Holiday, PiiVault,
                               RosterAssignment)
from backend.domain.policy import PICKUP, Policy
from backend.ingest.loader import decrypt


@dataclass(frozen=True)
class Demand:
    token: str
    shift_code: str
    lat: float
    lng: float
    protected: bool


def holiday_teams(session: Session, service_date: date) -> frozenset[str]:
    """Teams that are off on this date; "" (empty) means every team."""
    from backend.settings import settings

    site = str(settings()["site"]["code"])
    rows = session.scalars(select(Holiday).where(Holiday.service_date == service_date))
    teams = {row.team for row in rows if not row.site or row.site == site}
    # An empty team on a row applies to the whole site.
    if any(not row.team for row in rows if not row.site or row.site == site):
        teams.add("")
    return frozenset(teams)


def is_holiday_for(emp: Employee, holidays: frozenset[str]) -> bool:
    """True when a holiday row covers this employee's team (or the site)."""
    return "" in holidays or (emp.team or "") in holidays


def exclusion_reason(emp: Employee, avail: Availability | None, code: str,
                     direction: str, policy: Policy,
                     holidays: frozenset[str] = frozenset()) -> str | None:
    if getattr(emp, "active", True) is False:
        return "DEACTIVATED"
    if is_holiday_for(emp, holidays):
        return "HOLIDAY"
    if avail and avail.status != "OFFICE":
        return {"LEAVE": "ON_LEAVE"}.get(avail.status, avail.status)
    if not policy.cab_allowed(code, direction):
        return "OUTSIDE_WINDOW"
    if not emp.opt_in:
        return "NOT_OPTED_IN"
    if not emp.declaration_signed:
        return "NO_DECLARATION"
    if emp.grade not in policy.value("eligible_grades") and not emp.grade_exception:
        return "GRADE"
    if emp.transport_status == "SUSPENDED":
        return "SUSPENDED"
    if avail and not (avail.need_pickup if direction == PICKUP else avail.need_drop):
        return "CANCELLED"
    if not emp.served_area:
        return "OUTSIDE_AREA"
    if policy.is_protected(emp.gender) and policy.needs_consent(code) and not emp.night_consent:
        return "NO_CONSENT"
    return None


def demand_for(session: Session, service_date: date, direction: str,
               policy: Policy) -> tuple[list[Demand], dict[str, str]]:
    query = (
        select(RosterAssignment, Employee, PiiVault, Availability)
        .join(Employee, Employee.token == RosterAssignment.token)
        .join(PiiVault, PiiVault.token == Employee.token)
        .outerjoin(Availability, (Availability.token == Employee.token)
                   & (Availability.service_date == RosterAssignment.service_date))
        .where(RosterAssignment.service_date == service_date)
        .order_by(Employee.token)
    )
    holidays = holiday_teams(session, service_date)
    riders, excluded = [], {}
    for assignment, emp, vault, avail in session.execute(query):
        code = assignment.shift_code
        reason = exclusion_reason(emp, avail, code, direction, policy, holidays)
        if reason:
            excluded[emp.token] = reason
            continue
        source = vault.home_enc if policy.is_doorstep(code, direction) else vault.pickup_enc
        lat, lng = decrypt(source)
        riders.append(Demand(emp.token, code, lat, lng, policy.is_protected(emp.gender)))
    return riders, excluded