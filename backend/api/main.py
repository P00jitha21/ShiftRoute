"""ShiftRoute AI API."""
import json
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPAuthorizationCredentials

from agent.graph import persistent_checkpointer
from pydantic import BaseModel
from sqlalchemy import select

from backend.api import assistant, chat, disruptions, exports, jobs, web
from backend.api import admin as admin_router
from backend.api import adjustments as adjustments_router
from backend.api.alerts import raise_blocked_alerts, resolve_cleared_alerts
from backend.api.recheck import recheck_published_plan, recheck_future_published_plans
from backend.api.security import (bearer, issue_token, logout, logout_all,
                                   require, verify_password)
from backend.api.store import Job, LoginAttempt, UserAccount, create_api_tables
from backend.db.models import (AuditLog, PlanRun, RosterAssignment,
                               Trip, TripRider, Unassigned)
from backend.db.session import SessionLocal
from backend.optimiser import repair
from backend.safety.checker import publish
from backend.settings import ROOT, settings

log = logging.getLogger("shiftroute.api")


@asynccontextmanager
async def lifespan(_app):
    async with persistent_checkpointer():
        create_api_tables()
        jobs.fail_interrupted_jobs()
        yield


app = FastAPI(title="ShiftRoute AI", lifespan=lifespan)
app.include_router(disruptions.router)
app.include_router(assistant.router)
app.include_router(web.router)
app.include_router(chat.router)
app.include_router(admin_router.router)
app.include_router(adjustments_router.router)
app.mount("/app", StaticFiles(directory=ROOT / "web_dist", html=True, check_dir=False), name="web")

admin = require("admin")
staff = require("admin", "night_desk")
employee = require("employee")


class Login(BaseModel):
    username: str
    password: str


class JobRequest(BaseModel):
    kind: Literal["PLAN", "COMPARE", "OPTIMISE", "WEEK"]
    service_date: date


@app.post("/auth/login")
def login(body: Login, request: Request):
    now = datetime.now()
    limits = settings().get("auth", {})
    max_attempts = int(limits.get("login_attempt_limit", 5))
    window_seconds = int(limits.get("login_window_seconds", 300))
    lockout_seconds = int(limits.get("login_lockout_seconds", 300))
    client_address = request.client.host if request.client else "unknown"
    with SessionLocal() as session:
        attempt = session.get(LoginAttempt, (body.username, client_address))
        if attempt and attempt.locked_until and attempt.locked_until > now:
            raise HTTPException(429, "Too many attempts. Try again later.")
        user = session.get(UserAccount, body.username)
        if user is None or not verify_password(body.password, user.password_hash):
            if attempt is None:
                attempt = LoginAttempt(username=body.username,
                                       client_address=client_address,
                                       failure_count=0, window_started_at=now)
                session.add(attempt)
            if (now - attempt.window_started_at).total_seconds() >= window_seconds:
                attempt.failure_count = 0
                attempt.window_started_at = now
            attempt.failure_count += 1
            if attempt.failure_count >= max_attempts:
                attempt.locked_until = now + timedelta(seconds=lockout_seconds)
            session.commit()
            raise HTTPException(401, "Wrong username or password")
        if attempt is not None:
            session.delete(attempt)
            session.commit()
        if getattr(user, "active", True) is False:
            raise HTTPException(403, "This account is deactivated.")
        token = issue_token(user.username, client_address, session)
        session.commit()  # the session row must exist before the token is used
        return {"access_token": token, "role": user.role}


@app.post("/auth/logout")
def sign_out(user=Depends(require("admin", "night_desk", "employee")),
             credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    """Ends this session server-side; a copied token stops working at once."""
    return logout(credentials.credentials)


@app.post("/auth/logout-all")
def sign_out_everywhere(user=Depends(require("admin", "night_desk", "employee"))):
    """Signs the user out on every device."""
    return {"ended": logout_all(user.username)}


@app.post("/jobs", status_code=202)
def start_job(body: JobRequest, user=Depends(admin)):
    return {"job_id": jobs.submit(body.kind, body.service_date, user.username)}


@app.get("/jobs/{job_id}")
def job_status(job_id: int, _user=Depends(staff)):
    with SessionLocal() as session:
        job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "No such job")
    return {"id": job.id, "kind": job.kind, "status": job.status,
            "stage": job.stage, "error": job.error,
            "result": json.loads(job.result) if job.result else None}


@app.post("/jobs/{job_id}/apply")
def apply_roster(job_id: int, user=Depends(admin)):
    with SessionLocal() as session, session.begin():
        job = session.get(Job, job_id, with_for_update=True)
        if (job is None or job.kind not in ("OPTIMISE", "WEEK")
                or job.status != "DONE"):
            raise HTTPException(409, "Not a finished roster proposal")
        result = json.loads(job.result)
        if result["applied"]:
            raise HTTPException(409, "Already applied")
        if job.kind == "WEEK":
            from backend.optimiser.weekly import apply_week

            count = apply_week(session, result, user.username)
            week_days = [date.fromisoformat(day) for day in result["days"]]
            job.result = json.dumps({**result, "applied": True})
            session.add(AuditLog(actor=user.username, action="WEEK_ROSTER_APPLIED",
                                 detail=f"job {job_id}: {count} assignments"))
        else:
            count = None
            changes = result["changes"]
            service_day = job.service_date
            rows = session.scalars(select(RosterAssignment).where(
                RosterAssignment.service_date == job.service_date,
                RosterAssignment.token.in_(changes)))
            for row in rows:
                row.shift_code = changes[row.token]
            job.result = json.dumps({**result, "applied": True})
            session.add(AuditLog(actor=user.username, action="ROSTER_APPLIED",
                                 detail=f"job {job_id}: {len(changes)} changes"))
    if job.kind == "WEEK":
        checked = recheck_future_published_plans(user.username, min(week_days))
        return {"changed_employees": count,
                "repair_note": ("The week was applied and published plans were "
                                "re-checked: " + ", ".join(checked)
                                if checked else "The week was applied. No published "
                                "plans needed a re-check.")}
    repair_note = (recheck_published_plan(service_day, user.username)
                   if changes else "No roster changes were applied.")
    return {"changed_employees": len(changes), "repair_note": repair_note}


@app.get("/plans/{run_id}")
def plan_detail(run_id: int, _user=Depends(staff)):
    with SessionLocal() as session:
        run = session.get(PlanRun, run_id)
        if run is None:
            raise HTTPException(404, "No such plan")
        trips = []
        for trip in session.scalars(select(Trip).where(Trip.run_id == run_id)):
            rider_rows = session.scalars(select(TripRider)
                                         .where(TripRider.trip_id == trip.id)
                                         .order_by(TripRider.seq)).all()
            trips.append({
                "id": trip.id, "direction": trip.direction, "cab": trip.vehicle_no,
                "cab_type": trip.cab_type, "escort": trip.escort_no,
                "escorted": bool(trip.escorted), "verdict": trip.safety_verdict,
                "published": bool(trip.published), "cost": float(trip.cost or 0),
                "start": trip.planned_start, "end": trip.planned_end,
                "stops": len(rider_rows),
                "km": round(float(trip.loaded_km or 0) + float(trip.empty_km or 0), 1),
                "riders": [{"code": r.token, "at": r.planned_at} for r in rider_rows]})
        unplaced = [{"code": u.token, "direction": u.direction, "reason": u.reason}
                    for u in session.scalars(
                        select(Unassigned).where(Unassigned.run_id == run_id))]
    trip_riders = sum(len(trip["riders"]) for trip in trips)
    served_riders = sum(
        len(trip["riders"]) for trip in trips
        if trip["verdict"] != "DISPATCH_BLOCKED")
    total_riders = trip_riders + len(unplaced)
    return {"id": run.id, "service_date": run.service_date, "status": run.status,
            "run_type": run.run_type, "distance_source": run.distance_source,
            "trips": trips, "unassigned": unplaced,
            # Share of riders served (not the share of trips cleared).
            "riders_served_pct": (
                round(100 * served_riders / total_riders) if total_riders else 0),
            "safety_compliance_pct": (
                round(100 * served_riders / total_riders) if total_riders else 0)}


@app.post("/plans/{run_id}/publish")
def publish_plan(run_id: int, user=Depends(admin)):
    with SessionLocal() as session:
        run = session.get(PlanRun, run_id)
    if run is None or run.status != "DRAFT" or run.run_type == "REPAIR":
        raise HTTPException(409, "Only a draft plan can be published")
    with SessionLocal() as session:
        try:
            result = publish(session, run_id, user.username)
        except ValueError as error:
            raise HTTPException(409, str(error))
    return {**result, "alerts": raise_blocked_alerts(run_id),
            "cleared": resolve_cleared_alerts(run_id)}


def download(content, media_type: str, name: str) -> Response:
    return Response(content, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/exports/roster.xlsx")
def export_roster(week_start: date, _user=Depends(admin)):
    with SessionLocal() as session:
        data = exports.roster_xlsx(session, week_start)
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return download(data, kind, "roster.xlsx")


@app.get("/exports/{run_id}/{report}.csv")
def export_report(run_id: int, report: Literal["manifest", "audit"],
                  _user=Depends(staff)):
    builder = exports.manifest_csv if report == "manifest" else exports.audit_csv
    with SessionLocal() as session:
        if session.get(PlanRun, run_id) is None:
            raise HTTPException(404, "No such plan")
        data = builder(session, run_id)
    return download(data, "text/csv", f"{report}_{run_id}.csv")