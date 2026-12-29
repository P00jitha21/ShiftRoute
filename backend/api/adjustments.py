"""Chat-adjustable plan changes, re-checked by the safety checker (gap 8).

Each endpoint is admin-only and approval-gated in the assistant. Every change
re-runs the day's re-check so an unsafe trip is held instead of silently
publishing something the safety rules reject.
"""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select

from backend.api.alerts import raise_blocked_alerts, resolve_cleared_alerts
from backend.api.recheck import recheck_published_plan
from backend.api.security import require
from backend.db.models import AuditLog, Availability, RosterAssignment, Trip, TripRider
from backend.db.session import SessionLocal
from backend.domain.context import load_policy
from backend.settings import settings

router = APIRouter(prefix="/adjustments", tags=["adjustments"])
admin = require("admin")


class ShiftChange(BaseModel):
    token: str
    service_date: date
    shift_code: str


class RiderMove(BaseModel):
    token: str
    service_date: date
    direction: str


@router.post("/change-shift")
def change_shift(body: ShiftChange, user=Depends(admin)):
    """Move an employee to another eligible shift and re-check the plan."""
    policy = load_policy()
    with SessionLocal() as session, session.begin():
        emp_row = session.get(RosterAssignment, (body.token, body.service_date))
        if emp_row is None:
            raise HTTPException(404, f"{body.token} is not rostered on that date")
        if body.shift_code not in settings()["shifts"]:
            raise HTTPException(422, f"Unknown shift {body.shift_code}")
        if body.shift_code != emp_row.shift_code:
            emp_row.shift_code = body.shift_code
            session.add(AuditLog(actor=user.username, action="SHIFT_CHANGED",
                                 detail=f"{body.token} {body.service_date} -> "
                                        f"{body.shift_code}"))
    note = recheck_published_plan(body.service_date, user.username)
    return {"saved": True, "token": body.token,
            "shift_code": body.shift_code, "note": note}


@router.post("/move-rider")
def move_rider(body: RiderMove, user=Depends(admin)):
    """Take a rider off their current trip and re-solve that day's plan."""
    if body.direction not in ("PICKUP", "DROP"):
        raise HTTPException(422, "Direction must be PICKUP or DROP")
    from backend.optimiser import repair

    with SessionLocal() as session:
        run = repair.published_run(session, body.service_date)
        if run is None:
            raise HTTPException(409, "No published plan for that date")
        mine = session.execute(
            select(Trip, TripRider).join(TripRider, TripRider.trip_id == Trip.id)
            .where(Trip.run_id == run.id, TripRider.token == body.token,
                   Trip.direction == body.direction)).first()
        if mine is None:
            raise HTTPException(404, "That rider has no such trip")
        trip, rider = mine
    with SessionLocal() as session, session.begin():
        session.execute(delete(TripRider).where(TripRider.id == rider.id))
        session.add(AuditLog(actor=user.username, action="RIDER_MOVED",
                             detail=f"{body.token} {body.direction} "
                                    f"{body.service_date} off trip {trip.id}"))
    note = recheck_published_plan(body.service_date, user.username)
    with SessionLocal() as session:
        run = repair.published_run(session, body.service_date)
        if run is not None:
            raise_blocked_alerts(run.id)
            resolve_cleared_alerts(run.id)
    return {"saved": True, "token": body.token, "note": note}
