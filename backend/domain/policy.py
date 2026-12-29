import hashlib
import json
from datetime import date, datetime, time, timedelta

from backend.settings import load_yaml, settings

PICKUP, DROP = "PICKUP", "DROP"


def parse_time(text: str) -> time:
    return datetime.strptime(text, "%H:%M").time()


def in_window(t: time, start: time, end: time) -> bool:
    """Inclusive window that may cross midnight."""
    if start <= end:
        return start <= t <= end
    return t >= start or t <= end


class Policy:
    def __init__(self, rules: dict | None = None, shifts: dict | None = None):
        self.rules = rules or load_yaml("policy.yaml")["rules"]
        self.shifts = shifts or settings()["shifts"]

    def value(self, key: str):
        return self.rules[key]["value"]

    def optional(self, key: str, default=None):
        rule = self.rules.get(key)
        return rule["value"] if isinstance(rule, dict) and "value" in rule else default

    def ride_cap(self, at: datetime) -> float:
        """Ride-time limit for a wave at `at`; peak hours allow the policy's
        peak allowance when configured (clause 2.3.4)."""
        cap = self.optional("max_ride_peak_min")
        if cap is None:
            return self.value("max_ride_min")
        for start, end in settings()["travel"].get("peak_windows", []):
            if start <= at.hour < end:
                return cap
        return self.value("max_ride_min")

    def fingerprint(self) -> str:
        blob = json.dumps([self.rules, self.shifts], sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    def shift_times(self, code: str, service_date: date) -> tuple[datetime, datetime]:
        shift = self.shifts[code]
        start = datetime.combine(service_date, parse_time(shift["start"]))
        end = datetime.combine(service_date, parse_time(shift["end"]))
        if end <= start:
            end += timedelta(days=1)
        return start, end

    def _within(self, key: str, t: time) -> bool:
        lo, hi = (parse_time(x) for x in self.value(key))
        return in_window(t, lo, hi)

    def cab_allowed(self, code: str, direction: str) -> bool:
        key = "start" if direction == PICKUP else "end"
        window = "pickup_window" if direction == PICKUP else "drop_window"
        return self._within(window, parse_time(self.shifts[code][key]))

    def is_doorstep(self, code: str, direction: str) -> bool:
        key = "start" if direction == PICKUP else "end"
        return self._within("doorstep_window", parse_time(self.shifts[code][key]))

    def needs_consent(self, code: str) -> bool:
        start, end = self.shift_times(code, date(2000, 1, 2))
        lo, hi = (parse_time(x) for x in self.value("consent_window"))
        for offset in (-1, 0, 1):
            night_start = datetime.combine(date(2000, 1, 2) + timedelta(days=offset), lo)
            night_end = datetime.combine(date(2000, 1, 3) + timedelta(days=offset), hi)
            if start < night_end and end > night_start:
                return True
        return False

    def is_protected(self, gender: str) -> bool:
        return gender in self.value("protected_genders")