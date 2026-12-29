"""One-at-a-time background jobs so the screens never freeze."""
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from backend.api.store import Job
from backend.db.models import Employee, RunKpi
from backend.db.session import SessionLocal
from backend.domain import fleet
from backend.domain.context import day_demand, load_policy, office, policy_snapshot
from backend.domain.kpi import summarise, summarise_run
from backend.optimiser.baseline import manual_trips
from backend.optimiser.evaluate import evaluate, snapshot
from backend.optimiser.joint import optimise
from backend.optimiser.planner import plan_day
from backend.optimiser.repair import unavailable
from backend.optimiser.weekly import build_week
from backend.safety.checker import check_run
from backend.settings import settings

log = logging.getLogger("shiftroute.jobs")
pool = ThreadPoolExecutor(max_workers=1)

# Progress stages shown on screen while a job runs (gap 7).
STAGES = {"PLAN": ["FILTERING", "ROUTING", "SAFETY_CHECK"],
          "COMPARE": ["FILTERING", "ROUTING", "COMPARING"],
          "OPTIMISE": ["ROSTERING", "ROUTING"],
          "WEEK": ["FILTERING", "ROSTERING"]}


def _stage(job_id: int, stage: str) -> None:
    if not stage:
        return
    with SessionLocal() as session:
        session.execute(update(Job).where(Job.id == job_id).values(stage=stage))
        session.commit()


def _save_kpis(session, run_id: int, policy) -> dict | None:
    kpis = summarise_run(session, run_id, policy)
    if kpis is None:
        return None
    session.merge(RunKpi(run_id=run_id, kpis=json.dumps(kpis)))
    return kpis


def run_plan(job_id: int, day: date) -> dict:
    policy = load_policy()
    # Stages are set between transactions: SQLite allows one writer, so the
    # stage update must not overlap the planning transaction itself.
    _stage(job_id, "ROUTING")  # filtering was announced when the job started
    with SessionLocal() as session, fleet.fleet_snapshot(session):
        with policy_snapshot(policy):
            run = plan_day(session, day, *map(frozenset, unavailable(session, day)),
                           policy=policy)
            session.flush()
        session.commit()
        _stage(job_id, "SAFETY_CHECK")
        with policy_snapshot(policy):
            check_run(session, run.id)
            kpis = _save_kpis(session, run.id, policy)
        session.commit()
        return {"run_id": run.id, "kpis": kpis}


def run_compare(job_id: int, day: date) -> dict:
    policy = load_policy()
    with SessionLocal() as session, fleet.fleet_snapshot(session):
        data = snapshot(session)
        riders, wave_of = day_demand(session, day, policy)
        areas = {e.token: e.area for e in session.scalars(select(Employee))}
        broken, unavailable_escorts = unavailable(session, day)
        cabs = fleet.cabs_config()
        vehicles_by_type = fleet.vehicles_by_type(session)
    manual_fleet = {}
    for name, cab in cabs.items():
        ids = [v for v in vehicles_by_type.get(name, []) if v not in broken]
        manual_fleet[name] = {**cab, "ids": ids, "count": len(ids)}
    escort_count = max(0, len(fleet.escort_ids(session)) - len(unavailable_escorts))
    manual_resources = {
        "cabs": {name: [None] * cab["count"] for name, cab in manual_fleet.items()},
        "escorts": [None] * escort_count,
    }
    waves = {}
    for key, rider in riders.items():
        waves.setdefault((key[0], wave_of[key]), []).append(rider)
    manual = []
    manual_unplaced = []
    for (direction, wave_at), group in sorted(waves.items()):
        wave_unplaced = []
        manual += manual_trips(group, direction, wave_at, areas, office(),
                               manual_fleet, policy.ride_cap(wave_at),
                               escort_count, wave_unplaced, manual_resources)
        manual_unplaced.extend(f"{direction} {token}" for token in wave_unplaced)
    _stage(job_id, "ROUTING")
    optimised, _trips, _unplaced = evaluate(data, day, policy)
    with SessionLocal() as session:
        _before, joint, changes = optimise(session, data, day, policy)
    manual_kpis = summarise(manual, policy, len(manual_unplaced))
    comparable = manual_kpis["riders_carried"] == optimised["riders_carried"]
    _stage(job_id, "COMPARING")
    return {"manual": manual_kpis, "manual_unplaced": manual_unplaced,
            "optimised": optimised,
            "with_roster": joint, "shift_changes": len(changes),
            "riders_comparable": comparable}


def run_optimise(job_id: int, day: date) -> dict:
    _stage(job_id, "ROSTERING")
    with SessionLocal() as session:
        data = snapshot(session)
        before, after, changes = optimise(session, data, day, load_policy())
    return {"before": before, "after": after, "changes": changes, "applied": False}


def run_week(job_id: int, week_start: date) -> dict:
    _stage(job_id, "ROSTERING")
    with SessionLocal() as session:
        return build_week(session, week_start, load_policy())


HANDLERS = {"PLAN": run_plan, "COMPARE": run_compare, "OPTIMISE": run_optimise,
            "WEEK": run_week}


def _execute(job_id: int):
    with SessionLocal() as session:
        job = session.get(Job, job_id)
        job.status = "RUNNING"
        kind, day = job.kind, job.service_date
        session.commit()
    _stage(job_id, STAGES.get(kind, [""])[0])
    try:
        outcome = {"status": "DONE", "result": json.dumps(HANDLERS[kind](job_id, day))}
    except Exception:
        log.exception("Job %s failed", job_id)
        outcome = {"status": "FAILED",
                   "error": f"{kind} failed. See server log, job {job_id}."}
    with SessionLocal() as session:
        session.execute(update(Job).where(Job.id == job_id)
                        .values(active_key=None, stage=None, **outcome))
        session.commit()


def submit(kind: str, day: date, actor: str) -> int:
    key = f"{kind}|{day}"
    with SessionLocal() as session:
        job = Job(kind=kind, service_date=day, active_key=key, created_by=actor)
        session.add(job)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return session.scalars(select(Job.id).where(Job.active_key == key)).one()
        job_id = job.id
    pool.submit(_execute, job_id)
    return job_id


def fail_interrupted_jobs():
    with SessionLocal() as session:
        session.execute(update(Job).where(Job.status.in_(["QUEUED", "RUNNING"]))
                        .values(status="FAILED", active_key=None, stage=None,
                                error="Server restarted"))
        session.commit()
