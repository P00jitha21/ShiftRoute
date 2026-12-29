"""Admin management: employees, cabs, escorts, users, holidays and headcount.

Every change writes an audit row; deactivate replaces delete so past trips
and audit stay intact; published plans for future dates are re-checked so
an unsafe trip is held at once (gap 2).
"""
import csv
import io
import secrets
from datetime import date, datetime, timedelta
from typing import Literal
from pathlib import Path

import pandas as pd

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from backend.api.recheck import recheck_future_published_plans
from backend.api.security import (hash_password, list_sessions,
                                  require, revoke_session, revoke_user_sessions)
from backend.api.store import UserAccount
from backend.db.models import (AuditLog, Employee, Escort, Holiday, PiiVault,
                               RosterAssignment, ShiftRequirement, Vehicle, VehicleType)
from backend.db.session import SessionLocal
from backend.domain import fleet
from backend.domain import clock
from backend.ingest.loader import decrypt, encrypt
from backend.ingest.schemas import EmployeeRow
from backend.settings import settings

router = APIRouter(prefix="/admin", tags=["admin"])
admin = require("admin")


def _audit(session, actor: str, action: str, detail: str) -> None:
    session.add(AuditLog(actor=actor, action=action, detail=detail[:300]))


def _audit_and_commit(session, actor: str, action: str, detail: str) -> None:
    _audit(session, actor, action, detail)
    session.commit()


def _recheck(actor: str) -> list[str]:
    try:
        return recheck_future_published_plans(actor)
    except Exception:
        return []


class VehicleIn(BaseModel):
    vehicle_no: str = Field(min_length=3, max_length=20)
    vehicle_type: str
    active: bool = True


class EscortIn(BaseModel):
    escort_id: str = Field(min_length=3, max_length=20)
    active: bool = True


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=50)
    role: Literal["admin", "night_desk", "employee"]
    emp_token: str | None = None
    password: str | None = Field(default=None, min_length=8, max_length=64)


class UserPatch(BaseModel):
    role: Literal["admin", "night_desk", "employee"] | None = None
    emp_token: str | None = None
    password: str | None = Field(default=None, min_length=8, max_length=64)
    active: bool | None = None


class EmployeePatch(BaseModel):
    gender: str | None = Field(default=None, pattern=r"^[FMO]$")
    grade: str | None = None
    team: str | None = None
    primary_skill: str | None = None
    other_skills: str | None = None
    eligible_shifts: list[str] | None = None
    night_consent: bool | None = None
    opt_in: bool | None = None
    declaration_signed: bool | None = None
    transport_status: str | None = Field(default=None, pattern=r"^(ACTIVE|SUSPENDED)$")
    grade_exception: bool | None = None
    served_area: bool | None = None
    area: str | None = None
    active: bool | None = None
    name: str | None = None
    phone: str | None = None
    address: str | None = None
    home_lat: float | None = None
    home_lng: float | None = None
    pickup_lat: float | None = None
    pickup_lng: float | None = None


class HolidayIn(BaseModel):
    site: str = ""
    team: str = ""
    service_date: date
    name: str


class RequirementIn(BaseModel):
    service_date: date
    shift_code: str
    skill: str
    min_headcount: int = Field(ge=0, le=1000)


class ShiftAssignmentIn(BaseModel):
    service_date: date
    employee_code: str
    shift_code: str


class VehicleStatusIn(BaseModel):
    active: bool
    service_date: date | None = None


# --- Employees ---------------------------------------------------------------


@router.get("/employees")
def list_employees(query: str = "", _user=Depends(admin)):
    """Codes, attributes and decrypted contact details for the admin screen.

    Names and addresses are decrypted server-side here; the assistant and
    the model only ever receive codes.
    """
    needle = query.strip().lower()
    with SessionLocal() as session:
        rows = session.execute(select(Employee, PiiVault)
                               .join(PiiVault, PiiVault.token == Employee.token)
                               .order_by(Employee.token)).all()
        people = []
        for emp, vault in rows:
            name, phone, address = decrypt(vault.name_enc), decrypt(vault.phone_enc), decrypt(vault.address_enc)
            home, pickup = decrypt(vault.home_enc), decrypt(vault.pickup_enc)
            item = {"code": emp.token, "gender": emp.gender, "grade": emp.grade,
                    "team": emp.team, "skill": emp.primary_skill,
                    "other_skills": emp.other_skills,
                    "eligible_shifts": emp.eligible_shifts.split(";"),
                    "night_consent": emp.night_consent, "opt_in": emp.opt_in,
                    "declaration_signed": emp.declaration_signed,
                    "transport_status": emp.transport_status,
                    "grade_exception": emp.grade_exception,
                    "served_area": emp.served_area, "area": emp.area,
                    "active": getattr(emp, "active", True),
                    "name": name, "phone": phone, "address": address,
                    "home": home, "pickup": pickup}
            if needle and needle not in " ".join(
                    str(value) for value in item.values()).lower():
                continue
            people.append(item)
    return {"employees": people}


@router.post("/employees", status_code=201)
def create_employee(row: EmployeeRow, user=Depends(admin)):
    """Create one employee with full validation; rejected reasons are returned."""
    from backend.ingest.loader import load_employees

    with SessionLocal() as session:
        report = load_employees(session, [row.model_dump()])
        if report["rejected"]:
            raise HTTPException(422, {"rejected": report["rejected"]})
        session.commit()
        token = session.scalars(select(Employee.token).order_by(
            Employee.token.desc())).first()
        _audit_and_commit(session, user.username, "EMPLOYEE_ADDED", f"token {token}")
    return {"loaded": report["loaded"], "token": token}


@router.patch("/employees/{token}")
def update_employee(token: str, body: EmployeePatch, user=Depends(admin)):
    with SessionLocal() as session:
        emp = session.get(Employee, token)
        if emp is None:
            raise HTTPException(404, "No employee with that code")
        vault = session.get(PiiVault, token)
        changed = []
        for field in ("gender", "grade", "team", "primary_skill", "other_skills",
                      "night_consent", "opt_in", "declaration_signed",
                      "transport_status", "grade_exception", "served_area", "area"):
            value = getattr(body, field)
            if value is not None and getattr(emp, field) != value:
                setattr(emp, field, value)
                changed.append(field)
        if body.eligible_shifts is not None:
            unknown = set(body.eligible_shifts) - set(settings()["shifts"])
            if unknown:
                raise HTTPException(422, f"unknown shifts: {sorted(unknown)}")
            emp.eligible_shifts = ";".join(body.eligible_shifts)
            changed.append("eligible_shifts")
        if body.active is not None:
            emp.active = body.active
            changed.append("active")
        if vault is not None:
            for field, column in (("name", "name_enc"), ("phone", "phone_enc"),
                                  ("address", "address_enc")):
                value = getattr(body, field)
                if value is not None:
                    setattr(vault, column, encrypt(value))
                    changed.append(field)
            if body.home_lat is not None or body.home_lng is not None:
                home = decrypt(vault.home_enc)
                vault.home_enc = encrypt([body.home_lat or home[0],
                                          body.home_lng or home[1]])
                changed.append("home")
            if body.pickup_lat is not None or body.pickup_lng is not None:
                pickup = decrypt(vault.pickup_enc)
                vault.pickup_enc = encrypt([body.pickup_lat or pickup[0],
                                           body.pickup_lng or pickup[1]])
                changed.append("pickup")
        _audit_and_commit(session, user.username, "EMPLOYEE_UPDATED",
                          f"{token}: {', '.join(sorted(changed))}")
    checked = _recheck(user.username)
    return {"saved": True, "changed": sorted(changed), "rechecked": checked}


@router.post("/employees/{token}/deactivate")
def deactivate_employee(token: str, user=Depends(admin)):
    with SessionLocal() as session:
        emp = session.get(Employee, token)
        if emp is None:
            raise HTTPException(404, "No employee with that code")
        if getattr(emp, "active", True) is False:
            raise HTTPException(409, "Already deactivated")
        emp.active = False
        _audit_and_commit(session, user.username, "EMPLOYEE_DEACTIVATED", token)
    # Their account cannot be used either; sessions end at once.
    with SessionLocal() as session:
        account = session.scalars(select(UserAccount).where(
            UserAccount.emp_token == token)).first()
        if account is not None:
            account.active = False
            session.add(account)
            session.commit()
            revoke_user_sessions(account.username)
    checked = _recheck(user.username)
    return {"deactivated": True, "rechecked": checked}


@router.post("/employees/{token}/activate")
def activate_employee(token: str, user=Depends(admin)):
    with SessionLocal() as session:
        emp = session.get(Employee, token)
        if emp is None:
            raise HTTPException(404, "No employee with that code")
        emp.active = True
        _audit_and_commit(session, user.username, "EMPLOYEE_ACTIVATED", token)
    return {"active": True}


# --- Fleet: vehicle types, vehicles, escorts ---------------------------------


@router.get("/fleet")
def fleet_overview(_user=Depends(admin)):
    with SessionLocal() as session:
        types = [{"name": t.name, "seats": t.seats, "per_trip": t.per_trip,
                  "per_km": t.per_km, "active": t.active}
                 for t in session.scalars(select(VehicleType))]
        vehicles = [{"vehicle_no": v.vehicle_no, "vehicle_type": v.vehicle_type,
                     "active": v.active, "updated_at": v.updated_at}
                    for v in session.scalars(select(Vehicle).order_by(Vehicle.vehicle_no))]
        escorts = [{"escort_id": e.escort_id, "active": e.active,
                    "updated_at": e.updated_at}
                   for e in session.scalars(select(Escort).order_by(Escort.escort_id))]
    if not types:  # fleet not seeded yet: show the YAML configuration
        seeded = _seed_now()
        return {"types": seeded["types"], "vehicles": [], "escorts": [],
                "note": "Seeded the fleet from settings.yaml; refresh."}
    return {"types": types, "vehicles": vehicles, "escorts": escorts}


def _seed_now() -> dict:
    with SessionLocal() as session:
        report = fleet.seed_fleet(session)
        session.commit()
    return report


@router.post("/vehicles", status_code=201)
def create_vehicle(body: VehicleIn, user=Depends(admin)):
    with SessionLocal() as session:
        if session.get(VehicleType, body.vehicle_type) is None:
            raise HTTPException(422, "Unknown vehicle type. Create it first.")
        if session.get(Vehicle, body.vehicle_no) is not None:
            raise HTTPException(409, "That vehicle number already exists")
        session.add(Vehicle(vehicle_no=body.vehicle_no,
                             vehicle_type=body.vehicle_type, active=body.active))
        _audit_and_commit(session, user.username, "VEHICLE_ADDED",
                          f"{body.vehicle_no} ({body.vehicle_type})")
    return {"saved": True}


@router.patch("/vehicles/{vehicle_no}")
def update_vehicle(vehicle_no: str, body: VehicleIn, user=Depends(admin)):
    with SessionLocal() as session:
        vehicle = session.get(Vehicle, vehicle_no)
        if vehicle is None:
            raise HTTPException(404, "No vehicle with that number")
        if body.vehicle_type != vehicle.vehicle_type:
            if session.get(VehicleType, body.vehicle_type) is None:
                raise HTTPException(422, "Unknown vehicle type")
            vehicle.vehicle_type = body.vehicle_type
        vehicle.active = body.active
        _audit_and_commit(session, user.username, "VEHICLE_UPDATED",
                          f"{vehicle_no} type={body.vehicle_type} active={body.active}")
    checked = _recheck(user.username)
    return {"saved": True, "rechecked": checked}


@router.post("/vehicles/{vehicle_no}/deactivate")
def deactivate_vehicle(vehicle_no: str, user=Depends(admin)):
    return update_vehicle(vehicle_no,
                          VehicleIn(vehicle_no=vehicle_no,
                                    vehicle_type=_vehicle_type_of(vehicle_no),
                                    active=False), user)


def _vehicle_type_of(vehicle_no: str) -> str:
    with SessionLocal() as session:
        vehicle = session.get(Vehicle, vehicle_no)
        if vehicle is None:
            raise HTTPException(404, "No vehicle with that number")
        return vehicle.vehicle_type


@router.post("/vehicles/{vehicle_no}/status")
def set_vehicle_status(vehicle_no: str, body: VehicleStatusIn, user=Depends(admin)):
    """Record a breakdown or restoration at any time (gap 8).

    With a published plan for the date, the repair is proposed at once and
    unsafe trips are held; before any plan exists the vehicle is simply
    unavailable for the next plan.
    """
    from backend.optimiser import repair

    day = body.service_date or date.fromisoformat(clock.today())
    with SessionLocal() as session:
        vehicle = session.get(Vehicle, vehicle_no)
        if vehicle is None and vehicle_no not in fleet.all_vehicle_ids(session):
            raise HTTPException(404, "No vehicle with that number")
        if vehicle is not None:
            vehicle.active = body.active
            vehicle.updated_at = datetime.now()
            session.add(vehicle)
        kind = "CAB_RESTORED" if body.active else "CAB_BREAKDOWN"
        _audit_and_commit(session, user.username, "VEHICLE_STATUS",
                          f"{vehicle_no} {kind} {day}")
    published = None
    with SessionLocal() as session:
        published = repair.published_run(session, day)
    note = "The fleet was updated. It will be used for the next plan."
    if published is not None:
        from backend.api.alerts import raise_blocked_alerts, resolve_cleared_alerts

        result = repair.propose(day, "CAB_BREAKDOWN" if not body.active
                                else "CAB_RESTORED", vehicle_no, user.username)
        raise_blocked_alerts(result["run_id"])
        resolve_cleared_alerts(result["run_id"])
        note = ("Recorded. Trips using this cab were held at once; the repair "
                "waits for approval." if not result.get("applied") else
                "Recorded and applied as urgent.")
    return {"saved": True, "service_date": str(day), "note": note}


@router.post("/escorts", status_code=201)
def create_escort(body: EscortIn, user=Depends(admin)):
    with SessionLocal() as session:
        if session.get(Escort, body.escort_id) is not None:
            raise HTTPException(409, "That escort ID already exists")
        session.add(Escort(escort_id=body.escort_id, active=body.active))
        _audit_and_commit(session, user.username, "ESCORT_ADDED", body.escort_id)
    return {"saved": True}


@router.patch("/escorts/{escort_id}")
def update_escort(escort_id: str, body: EscortIn, user=Depends(admin)):
    with SessionLocal() as session:
        escort = session.get(Escort, escort_id)
        if escort is None:
            raise HTTPException(404, "No escort with that ID")
        escort.active = body.active
        escort.updated_at = datetime.now()
        session.add(escort)
        _audit_and_commit(session, user.username, "ESCORT_UPDATED",
                          f"{escort_id} active={body.active}")
    checked = _recheck(user.username)
    return {"saved": True, "rechecked": checked}


@router.post("/escorts/{escort_id}/deactivate")
def deactivate_escort(escort_id: str, user=Depends(admin)):
    return update_escort(escort_id, EscortIn(escort_id=escort_id, active=False), user)


# --- Users -------------------------------------------------------------------


@router.get("/users")
def list_users(_user=Depends(admin)):
    with SessionLocal() as session:
        rows = session.scalars(select(UserAccount).order_by(UserAccount.username)).all()
        return {"users": [{"username": u.username, "role": u.role,
                           "emp_token": u.emp_token,
                           "active": getattr(u, "active", True)} for u in rows]}


def _credential_workbook_path() -> Path:
    from backend.settings import ROOT
    return ROOT / "data" / "user_credentials.xlsx"


def _sync_credentials(password_updates: dict[str, str] | None = None) -> None:
    password_updates = password_updates or {}
    path = _credential_workbook_path()
    existing_passwords = {}
    if path.exists():
        try:
            existing = pd.read_excel(path, sheet_name="Credentials", dtype=str).fillna("")
            existing_passwords = {
                str(row["username"]): str(row["password"])
                for _, row in existing.iterrows()
                if str(row.get("username", "")).strip()
            }
        except Exception:
            existing_passwords = {}
    with SessionLocal() as session:
        accounts = session.scalars(select(UserAccount).order_by(UserAccount.username)).all()
        rows = [{
            "username": account.username,
            "password": password_updates.get(account.username,
                                             existing_passwords.get(account.username, "")),
            "role": account.role,
            "employee_code": account.emp_token or "",
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        } for account in accounts]
    frame = pd.DataFrame(rows, columns=[
        "username", "password", "role", "employee_code", "updated_at"])
    path = _credential_workbook_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        frame.to_excel(writer, index=False, sheet_name="Credentials")


@router.post("/users", status_code=201)
def create_user(body: UserIn, user=Depends(admin)):
    password = body.password or secrets.token_urlsafe(12)
    with SessionLocal() as session:
        if session.get(UserAccount, body.username) is not None:
            raise HTTPException(409, "That username already exists")
        if body.role == "employee" and not body.emp_token:
            raise HTTPException(422, "Employee accounts need an employee code")
        session.add(UserAccount(username=body.username,
                                password_hash=hash_password(password),
                                role=body.role, emp_token=body.emp_token))
        with SessionLocal() as domain:
            _audit(domain, user.username, "USER_ADDED", body.username)
            domain.commit()
        session.commit()
    _sync_credentials({body.username: password})
    return {"created": True, "username": body.username,
            "password_notice": "Password is generated securely and is not displayed."}


@router.patch("/users/{username}")
def update_user(username: str, body: UserPatch, user=Depends(admin)):
    with SessionLocal() as session:
        account = session.get(UserAccount, username)
        if account is None:
            raise HTTPException(404, "No user with that name")
        changed = []
        if body.role is not None:
            account.role = body.role
            changed.append("role")
        if body.emp_token is not None:
            account.emp_token = body.emp_token
            changed.append("emp_token")
        if body.active is not None:
            account.active = body.active
            changed.append("active")
        if body.password is not None:
            account.password_hash = hash_password(body.password)
            changed.append("password")
        session.add(account)
        session.commit()
    if body.password is not None or body.active is False:
        revoke_user_sessions(username)  # a password change or deactivation
    with SessionLocal() as domain:
        _audit_and_commit(domain, user.username, "USER_UPDATED",
                          f"{username}: {', '.join(changed)}")
    return {"saved": True, "changed": changed}


@router.post("/users/{username}/password-reset")
def reset_password(username: str, user=Depends(admin)):
    password = secrets.token_urlsafe(12)
    with SessionLocal() as session:
        account = session.get(UserAccount, username)
        if account is None:
            raise HTTPException(404, "No user with that name")
        account.password_hash = hash_password(password)
        session.add(account)
        session.commit()
    revoke_user_sessions(username)
    with SessionLocal() as domain:
        _audit_and_commit(domain, user.username, "PASSWORD_RESET", username)
    _sync_credentials({username: password})
    return {"username": username,
            "password_notice": "Password reset securely. Sessions were revoked.",
            "password_set": True}


@router.post("/users/{username}/deactivate")
def deactivate_user(username: str, user=Depends(admin)):
    update_user(username, UserPatch(active=False), user)
    return {"deactivated": True}


@router.get("/users/{username}/sessions")
def user_sessions(username: str, _user=Depends(admin)):
    return {"sessions": list_sessions(username)}


@router.delete("/sessions/{session_id}")
def admin_revoke_session(session_id: str, user=Depends(admin)):
    from backend.api.security import revoke_session as revoke

    if not revoke(session_id):
        raise HTTPException(404, "No live session with that id")
    with SessionLocal() as domain:
        _audit_and_commit(domain, user.username, "SESSION_REVOKED", session_id)
    return {"revoked": True}


# --- Holidays (gap 6) ----------------------------------------------------------


@router.get("/holidays")
def list_holidays(from_day: date | None = None, to_day: date | None = None,
                  _user=Depends(admin)):
    with SessionLocal() as session:
        query = select(Holiday).order_by(Holiday.service_date)
        if from_day is not None:
            query = query.where(Holiday.service_date >= from_day)
        if to_day is not None:
            query = query.where(Holiday.service_date <= to_day)
        rows = session.scalars(query).all()
    return {"holidays": [{"id": h.id, "site": h.site, "team": h.team,
                          "service_date": str(h.service_date), "name": h.name}
                         for h in rows]}


@router.post("/holidays", status_code=201)
def add_holiday(body: HolidayIn, user=Depends(admin)):
    with SessionLocal() as session:
        session.add(Holiday(site=body.site, team=body.team,
                            service_date=body.service_date, name=body.name))
        _audit_and_commit(session, user.username, "HOLIDAY_ADDED",
                          f"{body.service_date} {body.name} team={body.team!r}")
    checked = _recheck(user.username)
    return {"saved": True, "rechecked": checked}


@router.delete("/holidays/{holiday_id}")
def remove_holiday(holiday_id: int, user=Depends(admin)):
    with SessionLocal() as session:
        holiday = session.get(Holiday, holiday_id)
        if holiday is None:
            raise HTTPException(404, "No holiday with that number")
        session.delete(holiday)
        _audit_and_commit(session, user.username, "HOLIDAY_REMOVED",
                          str(holiday_id))
    return {"removed": True}


# --- Shift requirements (gap 1) -------------------------------------------------


@router.get("/shift-requirements")
def shift_requirements(week_start: date, _user=Depends(admin)):
    days = [week_start + timedelta(days=offset) for offset in range(7)]
    with SessionLocal() as session:
        rows = session.scalars(select(ShiftRequirement).where(
            ShiftRequirement.service_date.in_(days))).all()
        people = []
        for employee_row, vault in session.execute(
                select(Employee, PiiVault).join(PiiVault, PiiVault.token == Employee.token)
                .order_by(Employee.token)).all():
            people.append({
                "token": employee_row.token,
                "name": decrypt(vault.name_enc),
                "skill": employee_row.primary_skill,
                "eligible_shifts": employee_row.eligible_shifts.split(";"),
            })
        assignments = session.scalars(select(RosterAssignment).where(
            RosterAssignment.service_date.in_(days))).all()
        assignment_map = {
            f"{row.service_date}|{row.token}": row.shift_code for row in assignments}
    by_skill = sorted({p["skill"] for p in people})
    return {"week_start": str(week_start),
            "days": [str(day) for day in days],
            "shifts": sorted(settings()["shifts"]),
            "skills": by_skill,
            "people": people,
            "assignments": assignment_map,
            "requirements": [{"service_date": str(r.service_date),
                              "shift_code": r.shift_code, "skill": r.skill,
                              "min_headcount": r.min_headcount} for r in rows]}


@router.post("/shift-requirements")
def put_shift_requirements(body: list[RequirementIn], user=Depends(admin)):
    with SessionLocal() as session:
        known_shifts = set(settings()["shifts"])
        for item in body:
            if item.shift_code not in known_shifts:
                raise HTTPException(422, f"Unknown shift {item.shift_code}")
            row = session.scalars(select(ShiftRequirement).where(
                ShiftRequirement.service_date == item.service_date,
                ShiftRequirement.shift_code == item.shift_code,
                ShiftRequirement.skill == item.skill)).first()
            if row is None:
                session.add(ShiftRequirement(
                    service_date=item.service_date, shift_code=item.shift_code,
                    skill=item.skill, min_headcount=item.min_headcount))
            else:
                row.min_headcount = item.min_headcount
                session.add(row)
        _audit_and_commit(session, user.username, "REQUIREMENTS_SAVED",
                          f"{len(body)} rows")
    return {"saved": len(body)}


@router.post("/shift-requirements/assignments")
def put_shift_assignments(body: list[ShiftAssignmentIn], user=Depends(admin)):
    known_shifts = set(settings()["shifts"])
    loaded = 0
    with SessionLocal() as session:
        for item in body:
            employee_row = session.get(Employee, item.employee_code)
            if employee_row is None:
                raise HTTPException(422, f"Unknown employee {item.employee_code}")
            if item.shift_code not in known_shifts:
                raise HTTPException(422, f"Unknown shift {item.shift_code}")
            if item.shift_code not in employee_row.eligible_shifts.split(";"):
                raise HTTPException(422, f"{item.employee_code} is not eligible for {item.shift_code}")
            session.merge(RosterAssignment(
                token=item.employee_code,
                service_date=item.service_date,
                shift_code=item.shift_code))
            loaded += 1
        _audit_and_commit(session, user.username, "SHIFT_ASSIGNMENTS_SAVED",
                          f"{loaded} assignments")
    checked = _recheck(user.username)
    return {"saved": loaded, "rechecked": checked}


@router.post("/shift-requirements/upload")
def upload_shift_requirements(file: UploadFile = File(...), user=Depends(admin)):
    """CSV columns: service_date, shift_code, skill, min_headcount."""
    content = file.file.read().decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(content)))
    items, rejected = [], []
    for line, row in enumerate(rows, start=2):
        try:
            items.append(RequirementIn(
                service_date=date.fromisoformat(row["service_date"].strip()),
                shift_code=row["shift_code"].strip().upper(),
                skill=row["skill"].strip(), min_headcount=int(row["min_headcount"])))
        except Exception as error:
            rejected.append({"line": line, "reason": str(error)})
    if items:
        put_shift_requirements(items, user)
    return {"loaded": len(items), "rejected": rejected}


# --- File uploads with rejected rows shown ------------------------------------


@router.post("/uploads/employees")
def upload_employees(file: UploadFile = File(...), user=Depends(admin)):
    from backend.ingest.loader import load_employees, read_table

    with SessionLocal() as session:
        report = load_employees(session, _read_upload(file))
        session.commit()
        _audit_and_commit(session, user.username, "EMPLOYEES_UPLOADED",
                          f"loaded={report['loaded']} rejected={len(report['rejected'])}")
    return report


@router.post("/uploads/roster")
def upload_roster(file: UploadFile = File(...), user=Depends(admin)):
    from backend.ingest.loader import load_roster, read_table

    with SessionLocal() as session:
        report = load_roster(session, _read_upload(file))
        session.commit()
        _audit_and_commit(session, user.username, "ROSTER_UPLOADED",
                          f"loaded={report['loaded']} rejected={len(report['rejected'])}")
    return report


@router.post("/uploads/availability")
def upload_availability(file: UploadFile = File(...), user=Depends(admin)):
    from backend.ingest.loader import load_availability, read_table

    with SessionLocal() as session:
        report = load_availability(session, _read_upload(file))
        session.commit()
        _audit_and_commit(session, user.username, "AVAILABILITY_UPLOADED",
                          f"loaded={report['loaded']} rejected={len(report['rejected'])}")
    return report


@router.post("/uploads/holidays")
def upload_holidays(file: UploadFile = File(...), user=Depends(admin)):
    rows = _read_upload(file)
    report = {"loaded": 0, "rejected": []}
    with SessionLocal() as session:
        for line, row in enumerate(rows, start=2):
            try:
                service_date = date.fromisoformat(str(row["service_date"]).strip())
                name = str(row["name"]).strip()
                if not name:
                    raise ValueError("name is required")
                session.add(Holiday(
                    service_date=service_date,
                    name=name,
                    site=str(row.get("site", "")).strip(),
                    team=str(row.get("team", "")).strip()))
                report["loaded"] += 1
            except Exception as error:
                report["rejected"].append({"line": line, "reason": str(error)})
        _audit_and_commit(session, user.username, "HOLIDAYS_UPLOADED",
                          f"loaded={report['loaded']} rejected={len(report['rejected'])}")
    return report


def _read_upload(file: UploadFile) -> list[dict]:
    """Save the upload to a temp file, parse it, then delete it."""
    import os
    import tempfile
    from pathlib import Path

    from backend.ingest.loader import read_table

    suffix = Path(file.filename or "upload.csv").suffix
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
        handle.write(file.file.read())
        path = handle.name
    try:
        return read_table(path)
    finally:
        os.unlink(path)
