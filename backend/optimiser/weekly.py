"""Headcount-driven weekly roster (gap 1).

One CP-SAT variable per person, day and eligible shift. Hard rules: required
headcount of people actually present (a known leave day removes the person),
consent, rest hours between shifts, a weekly hour limit and weekly offs; a
shortfall is recorded with a large penalty instead of failing. The
neighbour, lone-woman and cab-count terms from roster.py are kept. Every
limit comes from settings.yaml or policy.yaml; nothing is hardcoded.
"""
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ortools.sat.python import cp_model

from backend.db.models import Availability, Employee, RosterAssignment, ShiftRequirement
from backend.domain.context import load_policy
from backend.domain.eligibility import holiday_teams
from backend.optimiser.waves import build_waves
from backend.settings import settings


def week_days(week_start: date) -> list[date]:
    return [week_start + timedelta(days=offset) for offset in range(7)]


def requirements_for(session: Session, days: list[date]) -> dict:
    """{(service_date, shift_code, skill): min_headcount} for the week."""
    rows = session.scalars(select(ShiftRequirement).where(
        ShiftRequirement.service_date.in_(days)))
    return {(row.service_date, row.shift_code, row.skill): int(row.min_headcount)
            for row in rows}


def eligible_shifts_for(emp: Employee, policy) -> set[str]:
    allowed = set()
    for code in (emp.eligible_shifts or "").split(";"):
        if code not in settings()["shifts"]:
            continue
        if (policy.is_protected(emp.gender)
                and policy.needs_consent(code) and not emp.night_consent):
            continue
        allowed.add(code)
    return allowed


def unavailable_days(session: Session, days: list[date]) -> set[tuple[str, date]]:
    """(token, day) pairs with a known non-working status."""
    blocked = set()
    for row in session.scalars(select(Availability).where(
            Availability.service_date.in_(days))):
        if row.status != "OFFICE":
            blocked.add((row.token, row.service_date))
    return blocked


def holiday_days(session: Session, days: list[date], people) -> set[tuple[str, date]]:
    """(token, day) pairs covered by a site or team holiday."""
    pairs = set()
    for day in days:
        teams = holiday_teams(session, day)
        if not teams:
            continue
        for emp in people:
            if "" in teams or (emp.team or "") in teams:
                pairs.add((emp.token, day))
    return pairs


def build_week(session: Session, week_start: date, policy=None) -> dict:
    """Propose a whole-week roster from shift requirements."""
    policy = policy or load_policy()
    config = settings()
    roster_config = config["solver"]["roster"]
    weekly = config.get("weekly_roster", {})
    days = week_days(week_start)
    people = [emp for emp in session.scalars(select(Employee))
              if getattr(emp, "active", True) is not False]
    blocked = unavailable_days(session, days) | holiday_days(session, days, people)
    requirements = requirements_for(session, days)
    if not requirements:
        raise ValueError("No shift requirements uploaded for this week. "
                         "Add them on the Shift requirements screen first.")
    current = {(row.token, row.service_date): row.shift_code
                for row in session.scalars(select(RosterAssignment).where(
                    RosterAssignment.service_date.in_(days)))}
    by_skill = {}
    for emp in people:
        by_skill.setdefault(emp.primary_skill, []).append(emp)

    model = cp_model.CpModel()
    choice = {}   # (token, day, shift) -> BoolVar
    for emp in people:
        allowed = eligible_shifts_for(emp, policy)
        for day in days:
            options = allowed if (emp.token, day) not in blocked else set()
            if day.weekday() >= 5:
                night_options = {code for code in allowed if policy.needs_consent(code)}
                if night_options:
                    options = night_options
                else:
                    options = set()
            for code in sorted(options):
                choice[(emp.token, day, code)] = model.NewBoolVar(
                    f"{emp.token}_{day}_{code}")
            if not options:
                continue
            # At most one shift per day: a person may simply be off.
            model.AddAtMostOne(
                choice[(emp.token, day, code)] for code in sorted(options))

    cost = []
    shortfalls = {}
    # Required headcount of people actually present (gap 1).
    for (day, shift, skill), minimum in sorted(requirements.items()):
        present = [choice.get((emp.token, day, shift))
                   for emp in by_skill.get(skill, [])]
        present = [var for var in present if var is not None]
        short = model.NewIntVar(0, minimum, f"short_{day}_{shift}_{skill}")
        if present:
            model.Add(sum(present) + short >= minimum)
        else:
            model.Add(short >= minimum)
        cost.append(int(weekly.get("shortfall_penalty", 100000)) * short)
        shortfalls[(day, shift, skill)] = (short, minimum)

    # Rest hours between consecutive shifts.
    minimum_rest = int(config["joint"]["min_rest_hours"])
    for emp in people:
        for day_index in range(len(days) - 1):
            day, next_day = days[day_index], days[day_index + 1]
            for first in eligible_shifts_for(emp, policy):
                first_var = choice.get((emp.token, day, first))
                if first_var is None:
                    continue
                first_end = policy.shift_times(first, day)[1]
                for second in eligible_shifts_for(emp, policy):
                    second_var = choice.get((emp.token, next_day, second))
                    if second_var is None:
                        continue
                    second_start = policy.shift_times(second, next_day)[0]
                    if (second_start - first_end).total_seconds() < minimum_rest * 3600:
                        model.AddBoolOr([first_var.Not(), second_var.Not()])

    # Weekly hour limit and weekly offs: hard limits from settings.
    max_week_hours = int(weekly.get("max_week_hours", 48))
    weekly_offs = int(weekly.get("weekly_offs", 1))
    for emp in people:
        variables = []
        hour_terms = []
        for day in days:
            for code in eligible_shifts_for(emp, policy):
                var = choice.get((emp.token, day, code))
                if var is None:
                    continue
                variables.append(var)
                hours = (policy.shift_times(code, day)[1]
                         - policy.shift_times(code, day)[0]).total_seconds() / 3600
                hour_terms.append((int(round(hours)), var))
                if (emp.token, day) in current and current[(emp.token, day)] != code:
                    cost.append(int(roster_config["move_penalty"]) * var)
        if hour_terms:
            model.Add(sum(hours * var for hours, var in hour_terms) <= max_week_hours)
        if variables:
            model.Add(sum(variables) <= len(days) - weekly_offs)

    # Neighbour, lone-woman and cab-count terms, kept from roster.py.
    waves_of = {}
    for day in days:
        for direction in ("PICKUP", "DROP"):
            codes = [c for c in settings()["shifts"]
                     if policy.cab_allowed(c, direction)]
            for wave_at, wave_codes in build_waves(set(codes), direction, day, policy):
                for code in wave_codes:
                    waves_of.setdefault((day, code), []).append((direction, wave_at))
    groups: dict[tuple, list] = {}
    for emp in people:
        for day in days:
            for code in eligible_shifts_for(emp, policy):
                var = choice.get((emp.token, day, code))
                if var is None:
                    continue
                for direction, wave_at in waves_of.get((day, code), []):
                    group = (emp.area or "", day, wave_at)
                    groups.setdefault(group, []).append(
                        (policy.is_protected(emp.gender), var))
    seats = int(roster_config["seats"])
    for index, ((_area, _day, _wave), members) in enumerate(sorted(groups.items())):
        cabs = model.NewIntVar(0, len(members), f"cabs_{index}")
        model.Add(seats * cabs >= sum(var for _, var in members))
        cost.append(int(roster_config["cab_penalty"]) * cabs)
        men = [var for protected, var in members if not protected]
        alone = model.NewBoolVar(f"alone_{index}")
        for protected, var in members:
            if protected:
                model.AddBoolOr([var.Not(), alone, *men])
        cost.append(int(roster_config["protected_solo_penalty"]) * alone)

    model.Minimize(sum(cost))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(roster_config["seconds"])
    solver.parameters.random_seed = int(roster_config["seed"])
    if solver.Solve(model) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise ValueError("The weekly roster could not be solved with these "
                         "requirements and limits.")

    assignments = []
    changes = 0
    for emp in people:
        for day in days:
            picked = None
            for code in sorted(eligible_shifts_for(emp, policy)):
                var = choice.get((emp.token, day, code))
                if var is not None and solver.Value(var):
                    picked = code
                    break
            if picked is None:
                continue
            assignments.append({"token": emp.token, "service_date": str(day),
                                "shift_code": picked})
            if current.get((emp.token, day)) != picked:
                changes += 1
    shortfall_rows = []
    for (day, shift, skill), (short, minimum) in sorted(shortfalls.items()):
        missing = solver.Value(short)
        if missing:
            shortfall_rows.append({"service_date": str(day), "shift_code": shift,
                                   "skill": skill, "required": minimum,
                                   "assigned": minimum - missing})
    return {"week_start": str(week_start),
            "days": [str(day) for day in days],
            "assignments": assignments,
            "shortfalls": shortfall_rows,
            "changes_from_current": changes,
            "people_considered": len(people),
            "applied": False}


def apply_week(session: Session, result: dict, actor: str) -> int:
    """Write the approved weekly roster; the week needs workforce approval."""
    from backend.db.models import AuditLog

    week_start = date.fromisoformat(result["week_start"])
    days = week_days(week_start)
    removed = 0
    for row in session.scalars(select(RosterAssignment).where(
            RosterAssignment.service_date.in_(days))):
        session.delete(row)
        removed += 1
    for item in result["assignments"]:
        session.merge(RosterAssignment(
            token=item["token"],
            service_date=date.fromisoformat(str(item["service_date"])),
            shift_code=item["shift_code"]))
    session.add(AuditLog(actor=actor, action="WEEK_ROSTER_APPLIED",
                         detail=f"week {week_start}: {len(result['assignments'])} "
                                f"assignments, {removed} replaced"))
    return len(result["assignments"])
