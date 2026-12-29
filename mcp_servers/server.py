"""MCP tools. Run as: python -m mcp_servers.server admin|employee"""
import asyncio
import math
import os
import sys
from typing import Any, Literal

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import Context, FastMCP

from backend.settings import ROOT, settings

load_dotenv(ROOT / ".env")
API_URL = os.getenv("API_URL") or str(settings().get("api", {}).get(
    "base_url", "http://127.0.0.1:8000"))
PORTS = {"admin": settings()["mcp"]["ports"]["admin"],
         "employee": settings()["mcp"]["ports"]["employee"]}


def bounded_seconds(value: Any, default: float, lower: float, upper: float) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = default
    if not math.isfinite(seconds):
        seconds = default
    return min(max(seconds, lower), upper)


async def call(ctx: Context, method: str, path: str,
               request_timeout: float = 60, **kwargs) -> dict:
    request = ctx.request_context.request
    auth = request.headers.get("authorization") if request else None
    if not auth:
        return {"error": "Not signed in"}
    try:
        async with httpx.AsyncClient(base_url=API_URL,
                                     timeout=request_timeout) as client:
            response = await client.request(
                method, path, headers={"Authorization": auth}, **kwargs)
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return {"error": "The API could not complete the request"}
    if response.is_error:
        return {"error": data.get("detail"), "status": response.status_code}
    return data if isinstance(data, dict) else {"items": data}


async def get_policy(ctx: Context) -> dict:
    """Transport rules with their source clause."""
    return await call(ctx, "GET", "/assistant/policy")


async def workforce_snapshot(service_date: str, ctx: Context,
                             shift: str | None = None, skill: str | None = None,
                             status: str | None = None, area: str | None = None,
                             direction: Literal["pickup", "drop"] | None = None) -> dict:
    """Return roster counts and, when filtered, matching people.

    Args:
        service_date: Shift start date in YYYY-MM-DD format.
        shift: Optional shift code exactly as returned by a previous snapshot.
        skill: Optional primary skill name.
        status: Optional availability: OFFICE, WFH, ON_LEAVE, WEEK_OFF, or HOLIDAY.
        area: Optional employee work area; matching ignores case and surrounding spaces.
        direction: Optional cab leg filter: pickup or drop.
        ctx: Authenticated MCP request context.
    """
    params = {"service_date": service_date}
    params.update({key: value for key, value in {
        "shift": shift, "skill": skill, "status": status, "area": area,
        "direction": direction,
    }.items() if value is not None})
    return await call(ctx, "GET", "/ops/snapshot", params=params)


async def start_job(kind: Literal["PLAN", "COMPARE", "OPTIMISE", "WEEK"],
                    service_date: str, ctx: Context) -> dict:
    """Start a draft cab plan, a manual comparison, a one-day roster proposal
    or a headcount weekly roster.

    Args:
        kind: PLAN, COMPARE, OPTIMISE, or WEEK (the week starting service_date).
        service_date: Shift start date in YYYY-MM-DD format.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "POST", "/jobs",
                      json={"kind": kind, "service_date": service_date})


async def job_status(job_id: int, ctx: Context) -> dict:
    """Return a job status, stage and result, waiting briefly while it runs.

    Args:
        job_id: Identifier returned by start_job.
        ctx: Authenticated MCP request context.
    """
    agent_config = settings().get("agent", {})
    wait_seconds = bounded_seconds(
        agent_config.get("job_status_wait_seconds", 0), 0, 0, 30)
    poll_seconds = bounded_seconds(
        agent_config.get("job_status_poll_seconds", 0.5), 0.5, 0.1, 2)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_seconds
    path = f"/jobs/{job_id}"
    result = await call(ctx, "GET", path,
                        request_timeout=max(1, wait_seconds) if wait_seconds else 1)
    while result.get("status") not in {"DONE", "FAILED"} and loop.time() < deadline:
        remaining = max(0, deadline - loop.time())
        await asyncio.sleep(min(poll_seconds, remaining))
        remaining = max(0.1, deadline - loop.time())
        result = await call(ctx, "GET", path, request_timeout=min(60, remaining))
    return result


async def plan_details(run_id: int, ctx: Context) -> dict:
    """Return trips, riders, safety verdicts and unassigned riders of a plan.

    Args:
        run_id: Plan identifier returned by job_status.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "GET", f"/plans/{run_id}")


async def plan_summary(run_id: int, ctx: Context) -> dict:
    """Return plan counts with only the blocked or unassigned items.

    Use this first; ask for full plan details only when the user names a trip.

    Args:
        run_id: Plan identifier returned by job_status.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "GET", f"/plans/{run_id}/summary")


async def check_safety(service_date: str, ctx: Context) -> dict:
    """Read held trips, failed rules and unassigned riders from the published plan.

    Args:
        service_date: Shift start date in YYYY-MM-DD format.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "GET", "/ops/safety", params={"service_date": service_date})


async def report_event(service_date: str,
                       kind: Literal["SYNC", "ABSENT", "CAB_BREAKDOWN",
                                     "ESCORT_UNAVAILABLE", "CAB_RESTORED",
                                     "ESCORT_RESTORED"],
                       ctx: Context, ref: str = "") -> dict:
    """CHANGES DATA. Record a disruption or resource restoration and propose a repair.

    Args:
        service_date: Shift start date in YYYY-MM-DD format.
        kind: SYNC, ABSENT, CAB_BREAKDOWN, ESCORT_UNAVAILABLE, CAB_RESTORED,
            or ESCORT_RESTORED.
        ctx: Authenticated MCP request context.
        ref: Employee code, exact cab number, or escort ID when required. For
            restoration kinds, this ends the matching outage for the service date.

    The result reports whether the repair was applied or remains pending approval.
    """
    return await call(ctx, "POST", "/disruptions",
                      json={"service_date": service_date, "kind": kind, "ref": ref})


async def nearby_colleagues(code: str, ctx: Context) -> dict:
    """Return employee codes living near the specified employee.

    Args:
        code: Employee code.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "GET", f"/ops/nearby/{code}")


async def open_tickets(ctx: Context) -> dict:
    """List open help tickets for the admin and night desk.

    Args:
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "GET", "/tickets")


async def resolve_ticket(ticket_id: int, reply: str, ctx: Context) -> dict:
    """CHANGES DATA. Reply to an open ticket and close it.

    Args:
        ticket_id: Ticket identifier.
        reply: The reply text agreed with the ticket desk user.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "POST", f"/tickets/{ticket_id}/resolve",
                      json={"reply": reply})


async def change_shift(token: str, service_date: str, shift_code: str,
                       ctx: Context) -> dict:
    """CHANGES DATA. Move an employee to another eligible shift and re-check.

    Args:
        token: Employee code exactly as shown in the roster.
        service_date: Shift start date in YYYY-MM-DD format.
        shift_code: New shift code exactly as returned by a snapshot.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "POST", "/adjustments/change-shift",
                      json={"token": token, "service_date": service_date,
                            "shift_code": shift_code})


async def move_rider(token: str, service_date: str,
                     direction: Literal["PICKUP", "DROP"], ctx: Context) -> dict:
    """CHANGES DATA. Take a rider off their current trip and re-solve the day.

    Args:
        token: Employee code exactly as shown in the plan.
        service_date: Shift start date in YYYY-MM-DD format.
        direction: PICKUP or DROP.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "POST", "/adjustments/move-rider",
                      json={"token": token, "service_date": service_date,
                            "direction": direction})


async def set_vehicle_status(vehicle_no: str, active: bool, ctx: Context,
                              service_date: str | None = None) -> dict:
    """CHANGES DATA. Record a cab breakdown or restoration at any time.

    Args:
        vehicle_no: Exact vehicle number, such as SEDAN-01.
        active: True to restore the cab, False to record a breakdown.
        service_date: Optional shift start date in YYYY-MM-DD format; defaults
            to today.
        ctx: Authenticated MCP request context.
    """
    body = {"active": active}
    if service_date is not None:
        body["service_date"] = service_date
    return await call(ctx, "POST", f"/admin/vehicles/{vehicle_no}/status",
                      json=body)


async def update_employee(token: str, field: str, value: str, ctx: Context) -> dict:
    """CHANGES DATA. Change one attribute of an employee record.

    Args:
        token: Employee code exactly as shown on the admin screen.
        field: One of grade, team, primary_skill, other_skills, area,
            transport_status (ACTIVE or SUSPENDED), opt_in, night_consent,
            declaration_signed, served_area, or eligible_shifts (semicolon list).
        value: The new value as text, or true/false for booleans.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "PATCH", f"/admin/employees/{token}",
                      json={field: _coerce(value)})


def _coerce(value: str):
    lowered = value.strip().lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    return value


async def deactivate_employee(token: str, ctx: Context) -> dict:
    """CHANGES DATA. Deactivate an employee: history and audit stay intact.

    Args:
        token: Employee code exactly as shown on the admin screen.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "POST", f"/admin/employees/{token}/deactivate")


async def add_vehicle(vehicle_no: str, vehicle_type: str, ctx: Context) -> dict:
    """CHANGES DATA. Add a cab to the fleet.

    Args:
        vehicle_no: New vehicle number, such as SEDAN-17.
        vehicle_type: Existing vehicle type, such as SEDAN or MUV.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "POST", "/admin/vehicles",
                      json={"vehicle_no": vehicle_no, "vehicle_type": vehicle_type,
                            "active": True})


async def add_escort(escort_id: str, ctx: Context) -> dict:
    """CHANGES DATA. Add an escort to the fleet.

    Args:
        escort_id: New escort ID following the configured pattern.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "POST", "/admin/escorts",
                      json={"escort_id": escort_id, "active": True})


async def set_escort_status(escort_id: str, active: bool, ctx: Context) -> dict:
    """CHANGES DATA. Activate or deactivate an escort.

    Args:
        escort_id: Exact escort ID.
        active: True to activate, False to deactivate.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "PATCH", f"/admin/escorts/{escort_id}",
                      json={"escort_id": escort_id, "active": active})


async def my_trips(service_date: str, ctx: Context) -> dict:
    """Return the signed-in employee's trips, departure and drop home ETA.

    Args:
        service_date: Shift start date in YYYY-MM-DD format.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "GET", "/assistant/me/trips",
                      params={"service_date": service_date})


async def my_status(service_date: str, ctx: Context) -> dict:
    """Return the signed-in employee's availability and pickup/drop choices.

    Args:
        service_date: Shift start date in YYYY-MM-DD format.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "GET", "/me/status", params={"service_date": service_date})


async def set_my_status(service_date: str,
                        ctx: Context,
                        status: Literal["OFFICE", "WFH", "ON_LEAVE"] | None = None,
                        need_pickup: bool | None = None,
                        need_drop: bool | None = None) -> dict:
    """CHANGES DATA. Update availability for the signed-in employee.

    Args:
        service_date: Shift start date in YYYY-MM-DD format.
        ctx: Authenticated MCP request context.
        status: Optional OFFICE, WFH, or ON_LEAVE status.
        need_pickup: Optional pickup preference; omitted values remain unchanged.
        need_drop: Optional drop preference; omitted values remain unchanged.
    """
    body = {"service_date": service_date}
    body.update({key: value for key, value in {
        "status": status, "need_pickup": need_pickup, "need_drop": need_drop,
    }.items() if value is not None})
    return await call(ctx, "PATCH", "/me/status", json=body)


async def raise_ticket(subject: str, message: str, ctx: Context,
                       priority: Literal["NORMAL", "HIGH"] = "NORMAL") -> dict:
    """CHANGES DATA. Send a problem to the admin team.

    Args:
        subject: Short issue summary.
        message: Details to send to the admin team.
        priority: NORMAL or HIGH; HIGH is sent without an approval pause.
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "POST", "/tickets", json={
        "subject": subject, "message": message, "priority": priority})


async def my_tickets(ctx: Context) -> dict:
    """Return the signed-in employee's tickets and replies.

    Args:
        ctx: Authenticated MCP request context.
    """
    return await call(ctx, "GET", "/tickets/mine")


TOOLS = {
    "admin": [get_policy, workforce_snapshot, start_job, job_status, plan_details,
              plan_summary, check_safety, report_event, nearby_colleagues,
              open_tickets, resolve_ticket, change_shift, move_rider,
              set_vehicle_status, update_employee, deactivate_employee,
              add_vehicle, add_escort, set_escort_status],
    "employee": [get_policy, my_trips, my_status, set_my_status, raise_ticket,
                 my_tickets],
}


def main():
    audience = sys.argv[1] if len(sys.argv) > 1 else ""
    if audience not in TOOLS:
        raise SystemExit("Usage: python -m mcp_servers.server admin|employee")
    server = FastMCP(f"shiftroute-{audience}", host="127.0.0.1",
                     port=PORTS[audience], stateless_http=True)
    for tool in TOOLS[audience]:
        server.add_tool(tool)
    server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
