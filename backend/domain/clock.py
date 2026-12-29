import os
from datetime import datetime, timedelta

from backend import settings  # noqa: F401  (loads .env)
from backend.settings import settings as load_settings


def _derived_demo_day():
    """Earliest service_date in the loaded roster/availability data, or None.

    Nothing is hardcoded: with any dataset the demo day follows its own data.
    Used only when DEMO_TODAY / DEMO_NOW are not set in the environment.
    """
    try:
        from sqlalchemy import func, select

        from backend.db.models import Availability, RosterAssignment
        from backend.db.session import SessionLocal

        with SessionLocal() as session:
            day = session.scalar(select(func.min(RosterAssignment.service_date)))
            if day is None:
                day = session.scalar(select(func.min(Availability.service_date)))
        return day
    except Exception:
        return None


def demo_day() -> str | None:
    """The demo service date as an ISO string, from env or from the data."""
    fixed = os.getenv("DEMO_TODAY")
    if fixed:
        return fixed
    day = _derived_demo_day()
    return day.isoformat() if day is not None else None


def _pre_day_time() -> str:
    """Clock time used for "now" on the evening before the demo day."""
    return str(load_settings().get("demo", {}).get("pre_day_time", "18:00"))


def now() -> datetime:
    fixed = os.getenv("DEMO_NOW")
    if fixed:
        return datetime.fromisoformat(fixed)
    day = demo_day()
    if day is not None and not os.getenv("DEMO_TODAY"):
        # A time before the first trip: the evening before the demo day.
        eve = datetime.fromisoformat(day) - timedelta(days=1)
        try:
            hour, minute = (int(part) for part in _pre_day_time().split(":"))
        except ValueError:
            hour, minute = 18, 0
        return eve.replace(hour=hour, minute=minute)
    return datetime.now()


def today() -> str:
    return os.getenv("DEMO_TODAY") or demo_day() or now().date().isoformat()
