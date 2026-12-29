"""API for reporting disruptions and approving repairs."""
import json
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from backend.api.alerts import raise_blocked_alerts, resolve_cleared_alerts
from backend.api.security import require
from backend.db.session import SessionLocal
from backend.optimiser import repair

router = APIRouter(prefix="/disruptions", tags=["disruptions"])
staff = require("admin", "night_desk")


class Event(BaseModel):
    service_date: date
    kind: Literal["SYNC", "ABSENT", "CAB_BREAKDOWN", "ESCORT_UNAVAILABLE",
                  "CAB_RESTORED", "ESCORT_RESTORED"]
    ref: str = ""


@router.post("")
def report(body: Event, user=Depends(staff)):
    try:
        result = repair.propose(body.service_date, body.kind, body.ref, user.username)
    except ValueError as error:
        raise HTTPException(409, str(error))
    result["alerts"] = raise_blocked_alerts(result["run_id"])
    return result


@router.get("")
def pending(service_date: date, _user=Depends(staff)):
    """Proposals still awaiting approval, including those created from chat."""
    repair.ensure_table()
    with SessionLocal() as session:
        base = repair.published_run(session, service_date)
        rows = session.scalars(select(repair.Disruption).where(
            repair.Disruption.service_date == service_date,
            repair.Disruption.applied.is_(False),
            repair.Disruption.base_run_id == (base.id if base else 0))
            .order_by(repair.Disruption.id.desc()).limit(1)).all()
        return [{"disruption_id": d.id, "kind": d.kind, "ref": d.ref,
                 **{k: v for k, v in json.loads(d.summary).items() if k != "demand"}}
                for d in rows]


@router.post("/{disruption_id}/apply")
def approve(disruption_id: int, user=Depends(staff)):
    try:
        result = repair.apply(disruption_id, user.username)
    except ValueError as error:
        raise HTTPException(409, str(error))
    with SessionLocal() as session:
        run_id = session.get(repair.Disruption, disruption_id).repair_run_id
    return {**result, "alerts": raise_blocked_alerts(run_id),
            "cleared": resolve_cleared_alerts(run_id)}