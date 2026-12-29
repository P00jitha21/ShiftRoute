from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from backend.db.models import Base
from backend.settings import database_url

engine = create_engine(database_url(), pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def init_db(reset: bool = False) -> None:
    if reset:
        Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    migrate_schema()


def _columns(table: str) -> set[str]:
    inspector = inspect(engine)
    if table not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def _add_column(table: str, column: str, definition: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(
            f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))


def migrate_availability_source() -> None:
    """Mark pre-existing availability rows as imported before user updates."""
    if "availability" not in inspect(engine).get_table_names():
        return
    if "status_source" not in _columns("availability"):
        _add_column("availability", "status_source",
                    "VARCHAR(12) NOT NULL DEFAULT 'IMPORT'")


def migrate_schema() -> None:
    """Add columns introduced by later releases to existing databases.

    Fresh databases get every column from create_all; deployed ones are
    upgraded in place so past trips and audit history stay intact. Tables
    that do not exist yet (their module not imported) are skipped.
    """
    migrate_availability_source()
    if _columns("employees") and "active" not in _columns("employees"):
        _add_column("employees", "active", "BOOLEAN NOT NULL DEFAULT 1")
    if _columns("users"):
        if "active" not in _columns("users"):
            _add_column("users", "active", "BOOLEAN NOT NULL DEFAULT 1")
        if "stage" not in _columns("jobs"):
            _add_column("jobs", "stage", "VARCHAR(24) NULL")
    if _columns("plan_runs") and "distance_source" not in _columns("plan_runs"):
        _add_column("plan_runs", "distance_source", "VARCHAR(20) NULL")
    from backend.api.assistant import migrate_ticket_source

    migrate_ticket_source()
