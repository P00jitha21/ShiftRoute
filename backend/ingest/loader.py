import hashlib
import hmac
import json
from datetime import date
from pathlib import Path

import h3
import pandas as pd
from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import Availability, Employee, PiiVault, RosterAssignment
from backend.domain.policy import Policy
from backend.ingest.schemas import EmployeeRow
from backend.settings import pii_key, settings


def read_table(path: str | Path) -> list[dict]:
    path = Path(path)
    reader = pd.read_excel if path.suffix.lower() in (".xlsx", ".xls") else pd.read_csv
    return reader(path, dtype=str).fillna("").to_dict("records")


def ref_hash(employee_id: str) -> str:
    return hmac.new(pii_key(), employee_id.strip().encode(), hashlib.sha256).hexdigest()


def encrypt(value) -> str:
    return Fernet(pii_key()).encrypt(json.dumps(value).encode()).decode()


def decrypt(value: str):
    return json.loads(Fernet(pii_key()).decrypt(value.encode()))


def load_employees(session: Session, rows: list[dict]) -> dict:
    policy = Policy()
    report = {"loaded": 0, "rejected": [], "warnings": []}
    seen: set[str] = set()
    next_no = 1 + max((int(token.split("_")[1])
                       for token in session.scalars(select(Employee.token))), default=0)

    for line, raw in enumerate(rows, start=2):
        try:
            row = EmployeeRow(**raw)
        except ValidationError as exc:
            reasons = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'row'}: {e['msg']}" for e in exc.errors()
            )
            report["rejected"].append({"line": line, "reason": reasons})
            continue
        if row.employee_id in seen:
            report["rejected"].append({"line": line, "reason": "duplicate employee_id"})
            continue
        seen.add(row.employee_id)

        shifts = row.eligible_shifts
        if policy.is_protected(row.gender) and not row.night_consent:
            allowed = [s for s in shifts if not policy.needs_consent(s)]
            if not allowed:
                report["rejected"].append(
                    {"line": line, "reason": "only night shifts listed, no consent"})
                continue
            if allowed != shifts:
                report["warnings"].append(
                    {"line": line, "reason": "night shifts removed: no consent"})
            shifts = allowed

        digest = ref_hash(row.employee_id)
        emp = session.scalar(select(Employee).where(Employee.ref_hash == digest))
        if emp is None:
            emp = Employee(token=f"EMP_{next_no:04d}", ref_hash=digest)
            next_no += 1
        emp.gender, emp.grade, emp.team = row.gender, row.grade, row.team
        emp.primary_skill, emp.other_skills = row.primary_skill, row.other_skills
        emp.eligible_shifts = ";".join(shifts)
        emp.night_consent, emp.opt_in = row.night_consent, row.transport_opt_in
        emp.declaration_signed = row.declaration_signed
        emp.transport_status, emp.served_area = row.transport_status, row.served_area
        emp.area = row.area
        emp.h3_cell = h3.latlng_to_cell(row.home_lat, row.home_lng, settings()["h3_resolution"])
        session.add(emp)
        session.flush()
        session.merge(PiiVault(
            token=emp.token,
            name_enc=encrypt(row.name),
            phone_enc=encrypt(row.phone),
            address_enc=encrypt(row.address),
            home_enc=encrypt([row.home_lat, row.home_lng]),
            pickup_enc=encrypt([row.pickup_lat, row.pickup_lng]),
        ))
        report["loaded"] += 1
    return report


def _tokens(session: Session) -> dict[str, Employee]:
    return {e.ref_hash: e for e in session.scalars(select(Employee))}


def load_roster(session: Session, rows: list[dict]) -> dict:
    policy, people = Policy(), _tokens(session)
    report = {"loaded": 0, "rejected": []}
    for line, row in enumerate(rows, start=2):
        emp = people.get(ref_hash(row["employee_id"]))
        code = row["shift_code"].strip().upper()
        if emp is None or code not in policy.shifts:
            report["rejected"].append({"line": line, "reason": "unknown employee or shift"})
        elif code not in emp.eligible_shifts.split(";"):
            report["rejected"].append({"line": line, "reason": "not eligible or no consent"})
        else:
            session.merge(RosterAssignment(
                token=emp.token,
                service_date=date.fromisoformat(row["service_date"]),
                shift_code=code))
            report["loaded"] += 1
    return report


def load_availability(session: Session, rows: list[dict]) -> dict:
    people = _tokens(session)
    report = {"loaded": 0, "rejected": []}
    for line, row in enumerate(rows, start=2):
        emp = people.get(ref_hash(row["employee_id"]))
        status = row["status"].strip().upper()
        status = {"LEAVE": "ON_LEAVE"}.get(status, status)
        if emp is None or status not in {"OFFICE", "WFH", "ON_LEAVE", "HOLIDAY", "WEEK_OFF"}:
            report["rejected"].append({"line": line, "reason": "unknown employee or status"})
            continue
        session.merge(Availability(
            token=emp.token,
            service_date=date.fromisoformat(row["service_date"]),
            status=status, status_source="IMPORT",
            need_pickup=True, need_drop=True))
        report["loaded"] += 1
    return report