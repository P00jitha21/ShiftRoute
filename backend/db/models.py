from datetime import date, datetime

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Employee(Base):
    __tablename__ = "employees"
    token: Mapped[str] = mapped_column(String(16), primary_key=True)
    ref_hash: Mapped[str] = mapped_column(String(64), unique=True)
    gender: Mapped[str] = mapped_column(String(1))
    grade: Mapped[str] = mapped_column(String(40))
    team: Mapped[str] = mapped_column(String(60))
    primary_skill: Mapped[str] = mapped_column(String(40))
    other_skills: Mapped[str] = mapped_column(String(200), default="")
    eligible_shifts: Mapped[str] = mapped_column(String(100))
    night_consent: Mapped[bool]
    opt_in: Mapped[bool]
    declaration_signed: Mapped[bool]
    transport_status: Mapped[str] = mapped_column(String(12))
    grade_exception: Mapped[bool] = mapped_column(default=False)
    served_area: Mapped[bool]
    area: Mapped[str] = mapped_column(String(60))
    h3_cell: Mapped[str] = mapped_column(String(20), index=True)
    # Deactivated employees keep their history and audit trail but are no
    # longer planned or carried (gap 2: deactivate, never delete).
    active: Mapped[bool] = mapped_column(default=True)


class PiiVault(Base):
    __tablename__ = "pii_vault"
    token: Mapped[str] = mapped_column(ForeignKey("employees.token"), primary_key=True)
    name_enc: Mapped[str] = mapped_column(Text)
    phone_enc: Mapped[str] = mapped_column(Text)
    address_enc: Mapped[str] = mapped_column(Text)
    home_enc: Mapped[str] = mapped_column(Text)
    pickup_enc: Mapped[str] = mapped_column(Text)


class Availability(Base):
    __tablename__ = "availability"
    token: Mapped[str] = mapped_column(ForeignKey("employees.token"), primary_key=True)
    service_date: Mapped[date] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(10))
    status_source: Mapped[str] = mapped_column(String(12), default="USER")
    need_pickup: Mapped[bool] = mapped_column(default=True)
    need_drop: Mapped[bool] = mapped_column(default=True)


class Disruption(Base):
    __tablename__ = "disruptions"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    service_date: Mapped[date] = mapped_column()
    kind: Mapped[str] = mapped_column(String(24))
    ref: Mapped[str] = mapped_column(String(20), default="")
    base_run_id: Mapped[int] = mapped_column()
    repair_run_id: Mapped[int | None] = mapped_column(nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    applied: Mapped[bool] = mapped_column(default=False)
    created_by: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)


class RosterAssignment(Base):
    __tablename__ = "roster_assignments"
    token: Mapped[str] = mapped_column(ForeignKey("employees.token"), primary_key=True)
    service_date: Mapped[date] = mapped_column(primary_key=True)
    shift_code: Mapped[str] = mapped_column(String(8))


class PlanRun(Base):
    __tablename__ = "plan_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    service_date: Mapped[date] = mapped_column(index=True)
    run_type: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(12), default="DRAFT")
    # Filled only while live, so the unique index allows one published plan per site and date
    published_key: Mapped[str | None] = mapped_column(String(30), unique=True)
    policy_hash: Mapped[str] = mapped_column(String(16))
    # Which distance source produced this plan: neo4j, osrm, estimate (gap 4)
    distance_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)


class Trip(Base):
    __tablename__ = "trips"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("plan_runs.id"), index=True)
    direction: Mapped[str] = mapped_column(String(6))
    cab_type: Mapped[str] = mapped_column(String(12))
    vehicle_no: Mapped[str | None] = mapped_column(String(20))
    escorted: Mapped[bool]
    escort_no: Mapped[str | None] = mapped_column(String(20))
    planned_start: Mapped[datetime]
    planned_end: Mapped[datetime]
    loaded_km: Mapped[float]
    empty_km: Mapped[float] = mapped_column(default=0)
    cost: Mapped[float]
    safety_verdict: Mapped[str | None] = mapped_column(String(20))
    published: Mapped[bool] = mapped_column(default=False)


class TripRider(Base):
    __tablename__ = "trip_riders"
    __table_args__ = (UniqueConstraint("run_id", "direction", "token"),)
    trip_id: Mapped[int] = mapped_column(ForeignKey("trips.id"), primary_key=True)
    token: Mapped[str] = mapped_column(ForeignKey("employees.token"), primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("plan_runs.id"))
    direction: Mapped[str] = mapped_column(String(6))
    seq: Mapped[int]
    planned_at: Mapped[datetime]


class Unassigned(Base):
    __tablename__ = "unassigned_riders"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("plan_runs.id"))
    token: Mapped[str] = mapped_column(ForeignKey("employees.token"))
    direction: Mapped[str] = mapped_column(String(6))
    reason: Mapped[str] = mapped_column(String(30))


class SafetyCheck(Base):
    __tablename__ = "safety_checks"
    id: Mapped[int] = mapped_column(primary_key=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("trips.id"), index=True)
    rule_key: Mapped[str] = mapped_column(String(40))
    passed: Mapped[bool]
    detail: Mapped[str] = mapped_column(String(300), default="")


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(60))
    action: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(String(300))
    at: Mapped[datetime] = mapped_column(default=datetime.now)

# --- Fleet, headcount and calendar tables (gap 1, 2, 6) ---------------------

class VehicleType(Base):
    """Cab types with seats and rates, seeded once from settings.yaml."""
    __tablename__ = "vehicle_types"
    name: Mapped[str] = mapped_column(String(20), primary_key=True)
    seats: Mapped[int]
    per_trip: Mapped[float]
    per_km: Mapped[float]
    active: Mapped[bool] = mapped_column(default=True)
    updated_at: Mapped[datetime] = mapped_column(default=datetime.now,
                                                 onupdate=datetime.now)


class Vehicle(Base):
    """Individual cabs; deactivated vehicles stay for audit and history."""
    __tablename__ = "vehicles"
    vehicle_no: Mapped[str] = mapped_column(String(20), primary_key=True)
    vehicle_type: Mapped[str] = mapped_column(ForeignKey("vehicle_types.name"))
    active: Mapped[bool] = mapped_column(default=True)
    updated_at: Mapped[datetime] = mapped_column(default=datetime.now,
                                                 onupdate=datetime.now)


class Escort(Base):
    """Security escorts; IDs follow settings escorts.id_pattern."""
    __tablename__ = "escorts"
    escort_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    active: Mapped[bool] = mapped_column(default=True)
    updated_at: Mapped[datetime] = mapped_column(default=datetime.now,
                                                 onupdate=datetime.now)


class ShiftRequirement(Base):
    """Headcount demand per service date, shift and skill (gap 1)."""
    __tablename__ = "shift_requirements"
    __table_args__ = (UniqueConstraint("service_date", "shift_code", "skill"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    service_date: Mapped[date] = mapped_column(index=True)
    shift_code: Mapped[str] = mapped_column(String(8))
    skill: Mapped[str] = mapped_column(String(40))
    min_headcount: Mapped[int] = mapped_column(default=0)


class Holiday(Base):
    """Site or team holidays; team "" (or null) applies to every team."""
    __tablename__ = "holidays"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    site: Mapped[str] = mapped_column(String(10), default="")
    team: Mapped[str] = mapped_column(String(60), default="")
    service_date: Mapped[date] = mapped_column(index=True)
    name: Mapped[str] = mapped_column(String(60))


class RunKpi(Base):
    """KPI snapshot saved for every plan run (gap 7)."""
    __tablename__ = "run_kpis"
    run_id: Mapped[int] = mapped_column(ForeignKey("plan_runs.id"), primary_key=True)
    kpis: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(default=datetime.now,
                                                 onupdate=datetime.now)
