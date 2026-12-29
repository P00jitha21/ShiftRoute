"""Read-only operations data, help tickets and the chat endpoint."""
import logging
import re
from collections import Counter
from datetime import date, datetime
from typing import Literal, Sequence

import yaml
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from backend.api.recheck import recheck_published_plan
from backend.api.security import bearer, require
from backend.db.models import (AuditLog, Availability, Base, Employee, PlanRun,
                               PiiVault, RosterAssignment, SafetyCheck, Trip,
                               TripRider, Unassigned)
from backend.db.session import SessionLocal, engine
from backend.domain import clock
from backend.domain.context import load_policy
from backend.domain.eligibility import exclusion_reason
from backend.domain.cutoffs import legs, refusal
from backend.domain.policy import DROP, PICKUP
from backend.optimiser import repair
from backend.settings import ROOT, settings

router = APIRouter(tags=["assistant"])
log = logging.getLogger("shiftroute.assistant")
staff = require("admin", "night_desk")
employee = require("employee")
everyone = require("admin", "night_desk", "employee")


class Ticket(Base):
    __tablename__ = "tickets"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(20))
    subject: Mapped[str] = mapped_column(String(120))
    message: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10), default="OPEN")
    # USER tickets come from employees; SYSTEM tickets are raised by the app
    # (for example "No cab") and can be auto-resolved once a cab is found.
    source: Mapped[str] = mapped_column(String(10), default="USER")
    reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


def migrate_ticket_source() -> None:
    """Older databases predate the ticket source column; add it once."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if "tickets" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("tickets")}
    if "source" not in columns:
        with engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE tickets ADD COLUMN source "
                "VARCHAR(10) NOT NULL DEFAULT 'USER'"))


def tickets_db():
    Ticket.__table__.create(engine, checkfirst=True)
    migrate_ticket_source()
    return SessionLocal()


def mask(text: str, sensitive_values: Sequence[str] = ()) -> str:
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email]", text)
    text = re.sub(r"(?<!\w)\+?\d[\d\s-]{8,}\d(?!\w)",
                  lambda m: m.group() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", m.group())
                  else "[phone]", text)
    for value in sorted({value.strip() for value in sensitive_values if value.strip()},
                        key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", "[private]",
                      text, flags=re.IGNORECASE)
    return text


def stored_pii_values() -> list[str]:
    """Load exact employee names and addresses only for server-side redaction."""
    from backend.ingest.loader import decrypt

    try:
        with SessionLocal() as session:
            vaults = session.scalars(select(PiiVault)).all()
        return [
            str(value)
            for vault in vaults
            for value in (decrypt(vault.name_enc), decrypt(vault.address_enc))
            if isinstance(value, str) and value.strip()
        ]
    except Exception as error:
        raise RuntimeError("Private data could not be loaded for redaction") from error


class NewTicket(BaseModel):
    subject: str = Field(min_length=3, max_length=120)
    message: str = Field(min_length=3, max_length=1000)
    priority: Literal["NORMAL", "HIGH"] = "NORMAL"


class Reply(BaseModel):
    reply: str = Field(min_length=2, max_length=1000)


class StatusPatch(BaseModel):
    service_date: date
    status: Literal["OFFICE", "WFH", "ON_LEAVE"] | None = None
    need_pickup: bool | None = None
    need_drop: bool | None = None


def requested_status(body: StatusPatch, availability: Availability | None) -> tuple[str, bool, bool]:
    current_status = availability.status if availability else "OFFICE"
    current_pickup = availability.need_pickup if availability else True
    current_drop = availability.need_drop if availability else True
    return (
        body.status if body.status is not None else current_status,
        body.need_pickup if body.need_pickup is not None else current_pickup,
        body.need_drop if body.need_drop is not None else current_drop,
    )


def confirmed_trip(trip: Trip, rider: TripRider, co_rider_count: int) -> dict:
    return {
        "direction": trip.direction,
        "status": "CONFIRMED",
        "cab": trip.vehicle_no,
        "cab_type": trip.cab_type,
        "time": rider.planned_at,
        "depart_time": trip.planned_start,
        "home_eta": rider.planned_at if trip.direction == DROP else None,
        "stop_number": rider.seq,
        "escort": bool(trip.escorted),
        "co_riders": co_rider_count,
    }


def as_dict(t: Ticket, sensitive_values: Sequence[str] = ()) -> dict:
    return {
        "id": t.id,
        "code": t.token,
        "subject": mask(t.subject, sensitive_values),
        "message": mask(t.message, sensitive_values),
        "priority": t.priority,
        "status": t.status,
        "source": getattr(t, "source", "USER"),
        "reply": mask(t.reply, sensitive_values) if t.reply else None,
    }


@router.get("/ops/snapshot")
def snapshot(service_date: date, shift: str | None = None,
             skill: str | None = None, status: str | None = None,
             area: str | None = None,
             direction: Literal["pickup", "drop"] | None = None,
             _user=Depends(staff)):
    policy = load_policy()
    with SessionLocal() as session:
        rows = session.execute(
            select(Employee, RosterAssignment.shift_code)
            .join(RosterAssignment, RosterAssignment.token == Employee.token)
            .where(RosterAssignment.service_date == service_date)).all()
        avail = {a.token: a for a in session.scalars(select(Availability).where(
            Availability.service_date == service_date))}
        people = []
        for emp, shift_code in rows:
            item = {"code": emp.token, "shift": shift_code, "area": emp.area,
                    "skill": emp.primary_skill,
                    "status": avail[emp.token].status if emp.token in avail else "OFFICE"}
            for leg_direction in (PICKUP, DROP):
                if not policy.cab_allowed(shift_code, leg_direction):
                    item[leg_direction] = "NO_CAB_FOR_SHIFT"
                else:
                    item[leg_direction] = exclusion_reason(
                        emp, avail.get(emp.token), shift_code, leg_direction, policy) or "CAB"
            people.append(item)
        try:
            run = repair.published_run(session, service_date)
        except AttributeError:
            run = None
        if run is not None:
            trip_details = session.execute(
                select(TripRider.token, Trip.vehicle_no, Trip.cab_type, Trip.cost)
                .join(Trip, Trip.id == TripRider.trip_id)
                .where(Trip.run_id == run.id, Trip.published.is_(True))).all()
            for item in people:
                detail = next((row for row in trip_details if row.token == item["code"]), None)
                item["vehicle"] = detail.vehicle_no if detail else ""
                item["cab_type"] = detail.cab_type if detail else ""
                item["cost"] = round(float(detail.cost), 2) if detail else None
    coming = [p for p in people if p["status"] == "OFFICE"]
    counts = {
        "coming_by_shift_and_skill": dict(Counter(
            f'{p["shift"]} / {p["skill"]}' for p in coming)),
        "cab_riders": {d: sum(p[d] == "CAB" for p in people) for d in (PICKUP, DROP)},
        "not_coming": dict(Counter(p["status"] for p in people if p["status"] != "OFFICE")),
    }
    response = {"service_date": service_date, "rostered": len(people),
                "counts": counts}
    filters = {
        "shift": shift.strip().upper() if shift and shift.strip() else None,
        "skill": skill.strip().casefold() if skill and skill.strip() else None,
        "status": status.strip().upper() if status and status.strip() else None,
        "area": area.strip().casefold() if area and area.strip() else None,
    }
    response["people"] = people
    if any(filters.values()) or direction is not None:
        matched = people
        if filters["shift"]:
            matched = [p for p in matched if p["shift"].upper() == filters["shift"]]
        if filters["skill"]:
            matched = [p for p in matched if p["skill"].casefold() == filters["skill"]]
        if filters["status"]:
            matched = [p for p in matched if p["status"].upper() == filters["status"]]
        if filters["area"]:
            matched = [p for p in matched
                       if p["area"] and p["area"].casefold() == filters["area"]]
        if direction is not None:
            direction_key = {"pickup": PICKUP, "drop": DROP}[direction]
            matched = [p for p in matched if p[direction_key] == "CAB"]
        response["people"] = matched
    return response


@router.get("/ops/safety")
def safety(service_date: date, _user=Depends(staff)):
    with SessionLocal() as session:
        run = session.scalars(select(PlanRun).where(
            PlanRun.service_date == service_date,
            PlanRun.published_key.is_not(None))).first()
        if run is None:
            return {"published": False, "note": "No published plan for this date"}
        trips = session.scalars(select(Trip).where(Trip.run_id == run.id)).all()
        failed = session.execute(
            select(SafetyCheck.trip_id, SafetyCheck.rule_key, SafetyCheck.detail)
            .join(Trip, Trip.id == SafetyCheck.trip_id)
            .where(Trip.run_id == run.id, SafetyCheck.passed.is_(False))).all()
        unplaced = session.scalars(select(Unassigned).where(
            Unassigned.run_id == run.id)).all()
        return {"published": True, "run_id": run.id,
                "live_trips": sum(bool(t.published) for t in trips),
                "held_trips": [t.id for t in trips if not t.published],
                "failed_rules": [{"trip": i, "rule": r, "detail": d}
                                 for i, r, d in failed],
                "unassigned": [{"code": u.token, "direction": u.direction,
                                "reason": u.reason} for u in unplaced]}


@router.get("/ops/nearby/{code}")
def nearby(code: str, _user=Depends(staff)):
    try:
        from backend.geo.graph import connect, nearby_colleagues
        with connect() as driver:
            return nearby_colleagues(driver, code)
    except Exception:
        log.exception("Graph lookup failed")
        raise HTTPException(503, "Proximity graph is not available")


@router.get("/assistant/policy")
def policy_text(_user=Depends(everyone)):
    with open(ROOT / "config" / "policy.yaml", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


@router.get("/me/status")
def my_status(service_date: date, user=Depends(employee)):
    with SessionLocal() as session:
        availability = session.get(Availability, (user.emp_token, service_date))
        roster = session.get(RosterAssignment, (user.emp_token, service_date))
    return {
        "service_date": service_date,
        "status": availability.status if availability else "OFFICE",
        "need_pickup": availability.need_pickup if availability else True,
        "need_drop": availability.need_drop if availability else True,
        "shift": roster.shift_code if roster else None,
    }


@router.patch("/me/status")
def patch_my_status(body: StatusPatch, user=Depends(employee)):
    if all(value is None for value in (body.status, body.need_pickup, body.need_drop)):
        raise HTTPException(422, "Provide at least one availability field to update")
    policy = load_policy()
    with SessionLocal() as session, session.begin():
        roster = session.get(RosterAssignment, (user.emp_token, body.service_date))
        if roster is None:
            raise HTTPException(404, "You have no shift on that date")
        availability = session.get(Availability, (user.emp_token, body.service_date))
        if availability and availability.status_source in {"IMPORT", "SYSTEM"} \
                and availability.status in {"WEEK_OFF", "HOLIDAY", "ON_LEAVE"}:
            raise HTTPException(409, "This status is managed by the approved roster.")
        old_status, old_pickup, old_drop = requested_status(
            StatusPatch(service_date=body.service_date), availability)
        next_status, next_pickup, next_drop = requested_status(body, availability)
        start, end = policy.shift_times(roster.shift_code, body.service_date)
        offered = tuple(policy.cab_allowed(roster.shift_code, leg)
                        for leg in (PICKUP, DROP))
        current = tuple(needed and available for needed, available in zip(
            legs(old_status, old_pickup, old_drop), offered))
        wanted = tuple(needed and available for needed, available in zip(
            legs(next_status, next_pickup, next_drop), offered))
        reason = refusal(start, end, clock.now(), current, wanted, settings()["cutoffs"])
        if reason:
            raise HTTPException(409, reason)
        if availability is None:
            availability = Availability(token=user.emp_token,
                                        service_date=body.service_date,
                                        status=next_status)
            session.add(availability)
        availability.status = next_status
        availability.status_source = "USER"
        availability.need_pickup = next_pickup
        availability.need_drop = next_drop
        session.add(AuditLog(actor=user.username, action="STATUS_CHANGED",
                             detail=f"{body.service_date} {next_status}"))
    return {"saved": True,
            "note": recheck_published_plan(body.service_date, user.username)}


@router.get("/assistant/me/trips")
def assistant_my_trips(service_date: date, user=Depends(employee)):
    with SessionLocal() as session:
        run = repair.published_run(session, service_date)
        if run is None:
            return []
        rows = session.execute(
            select(Trip, TripRider).join(TripRider, TripRider.trip_id == Trip.id)
            .where(Trip.run_id == run.id, TripRider.token == user.emp_token)).all()
        trips = []
        for trip, rider in rows:
            if not trip.published:
                trips.append({"direction": trip.direction, "status": "ON_HOLD"})
                continue
            co_riders = session.scalars(select(TripRider).where(
                TripRider.trip_id == trip.id,
                TripRider.token != user.emp_token)).all()
            trips.append(confirmed_trip(trip, rider, len(co_riders)))
        unplaced = session.scalars(select(Unassigned).where(
            Unassigned.run_id == run.id, Unassigned.token == user.emp_token)).all()
        trips.extend({"direction": row.direction, "status": "NOT_PLACED"}
                     for row in unplaced)
    return trips


@router.post("/tickets", status_code=201)
def create_ticket(body: NewTicket, user=Depends(employee)):
    private_values = stored_pii_values()
    with tickets_db() as session:
        ticket = Ticket(token=user.emp_token,
                        subject=mask(body.subject, private_values),
                        message=mask(body.message, private_values),
                        priority=body.priority)
        session.add(ticket)
        session.commit()
        return as_dict(ticket, private_values)


@router.get("/tickets/mine")
def my_tickets(user=Depends(employee)):
    private_values = stored_pii_values()
    with tickets_db() as session:
        return [as_dict(t, private_values) for t in session.scalars(
            select(Ticket).where(Ticket.token == user.emp_token).order_by(Ticket.id))]


@router.get("/tickets")
def open_tickets(_user=Depends(staff)):
    private_values = stored_pii_values()
    with tickets_db() as session:
        return [as_dict(t, private_values) for t in session.scalars(
            select(Ticket).where(Ticket.status == "OPEN")
            .order_by(Ticket.priority, Ticket.id))]


@router.post("/tickets/{ticket_id}/resolve")
def resolve_ticket(ticket_id: int, body: Reply, user=Depends(staff)):
    with tickets_db() as session:
        ticket = session.get(Ticket, ticket_id)
        if ticket is None or ticket.status != "OPEN":
            raise HTTPException(409, "No open ticket with that number")
        ticket.status, ticket.reply = "RESOLVED", body.reply
        session.add(AuditLog(actor=user.username, action="TICKET_RESOLVED",
                             detail=f"ticket {ticket_id}"))
        session.commit()
        return as_dict(ticket, stored_pii_values())
