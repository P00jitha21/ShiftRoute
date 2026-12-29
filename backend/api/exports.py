"""Masked files for WFM, transport and audit. Tokens only, no personal data."""
import io
from datetime import timedelta

import pandas as pd
from sqlalchemy import select

from backend.db.models import (AuditLog, PlanRun, RosterAssignment, SafetyCheck,
                               Trip, TripRider, Unassigned)


def roster_xlsx(session, start) -> bytes:
    rows = session.scalars(select(RosterAssignment).where(
        RosterAssignment.service_date >= start,
        RosterAssignment.service_date < start + timedelta(days=7)))
    frame = pd.DataFrame(
        [(r.token, r.service_date, r.shift_code) for r in rows],
        columns=["employee_code", "service_date", "shift"])
    buffer = io.BytesIO()
    frame.to_excel(buffer, index=False, sheet_name="Roster")
    return buffer.getvalue()


def manifest_csv(session, run_id: int) -> str:
    rows = session.execute(
        select(Trip, TripRider).join(TripRider, TripRider.trip_id == Trip.id)
        .where(Trip.run_id == run_id, Trip.published.is_(True))
        .order_by(Trip.id, TripRider.seq))
    frame = pd.DataFrame(
        [(t.id, t.vehicle_no, t.direction, r.seq, r.token, r.planned_at,
          "YES" if t.escorted else "NO", t.escort_no or "") for t, r in rows],
        columns=["trip", "cab", "direction", "stop", "rider_code", "eta",
                 "escort", "escort_id"])
    return frame.to_csv(index=False)


def audit_csv(session, run_id: int) -> str:
    run = session.get(PlanRun, run_id)
    approvals = session.scalars(
        select(AuditLog).where(AuditLog.action == "PUBLISH",
                               AuditLog.detail.like(f"run={run_id} %"))
        .order_by(AuditLog.id)).all()
    rows = session.execute(
        select(Trip, SafetyCheck).join(SafetyCheck, SafetyCheck.trip_id == Trip.id)
        .where(Trip.run_id == run_id).order_by(Trip.id, SafetyCheck.id))
    records = [
        (run_id, run.service_date, run.policy_hash, t.id, t.safety_verdict,
         c.rule_key, "PASS" if c.passed else "FAIL", c.detail)
        for t, c in rows
    ]
    unassigned = session.scalars(
        select(Unassigned).where(Unassigned.run_id == run_id).order_by(Unassigned.id))
    records.extend(
        (run_id, run.service_date, run.policy_hash, "", "UNASSIGNED", "rider_assignment",
         "FAIL", f"{row.direction} {row.token}: {row.reason}")
        for row in unassigned
    )
    frame = pd.DataFrame(records, columns=[
        "run", "service_date", "policy_version", "trip", "verdict",
        "rule", "result", "detail"])
    footer = "".join(f"# {a.at} {a.actor} {a.action} {a.detail}\n" for a in approvals)
    return frame.to_csv(index=False) + footer