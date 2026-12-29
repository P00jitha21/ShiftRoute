"""Tables used only by the API."""
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.models import Base, Disruption
from backend.db.session import SessionLocal, engine, migrate_schema


class UserAccount(Base):
    __tablename__ = "users"
    username: Mapped[str] = mapped_column(String(50), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))
    emp_token: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Deactivated accounts cannot sign in; past sessions are revoked at once.
    active: Mapped[bool] = mapped_column(default=True)


class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    username: Mapped[str] = mapped_column(String(50), primary_key=True)
    client_address: Mapped[str] = mapped_column(String(64), primary_key=True)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    window_started_at: Mapped[datetime] = mapped_column(DateTime)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(20))
    service_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(12), default="QUEUED")
    # Progress stage: filtering, rostering, routing, safety check (gap 7).
    stage: Mapped[str | None] = mapped_column(String(24), nullable=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    active_key: Mapped[str | None] = mapped_column(String(60), unique=True, nullable=True)
    created_by: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class UserSession(Base):
    """Server-side session behind each bearer token (gap 3).

    The token carries the session id; current_user rejects expired, idle or
    revoked sessions, so signing out (or an admin revoke) really ends access.
    """
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(50), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    client: Mapped[str] = mapped_column(String(64), default="")
    # Chat thread ids recorded on this session, expired with it when configured.
    thread_ids: Mapped[str] = mapped_column(Text, default="")


def create_api_tables():
    Base.metadata.create_all(engine, tables=[
        UserAccount.__table__, LoginAttempt.__table__, Job.__table__,
        UserSession.__table__, Disruption.__table__])
    migrate_schema()
    from backend.domain import fleet

    fleet.ensure_fleet_tables()
    with SessionLocal() as session:
        fleet.seed_fleet(session)
        session.commit()
