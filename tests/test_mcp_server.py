import asyncio
from datetime import date

import mcp_servers.server as mcp_server
import pytest
from backend.api.disruptions import Event


def test_set_my_status_sends_only_supplied_fields(monkeypatch):
    seen = {}

    async def fake_call(_ctx, method, path, **kwargs):
        seen.update(method=method, path=path, **kwargs)
        return {"saved": True}

    monkeypatch.setattr(mcp_server, "call", fake_call)

    result = asyncio.run(mcp_server.set_my_status(
        "2027-01-04", None, need_drop=False))

    assert result == {"saved": True}
    assert seen == {
        "method": "PATCH",
        "path": "/me/status",
        "json": {"service_date": "2027-01-04", "need_drop": False},
    }


def test_employee_tools_use_the_assistant_availability_routes(monkeypatch):
    seen = []

    async def fake_call(_ctx, method, path, **kwargs):
        seen.append((method, path, kwargs))
        return {}

    monkeypatch.setattr(mcp_server, "call", fake_call)
    asyncio.run(mcp_server.my_status("2027-01-04", None))
    asyncio.run(mcp_server.my_trips("2027-01-04", None))

    assert seen[0][:2] == ("GET", "/me/status")
    assert seen[1][:2] == ("GET", "/assistant/me/trips")


@pytest.mark.parametrize(
    ("kind", "ref"),
    [("CAB_RESTORED", "SEDAN-01"), ("ESCORT_RESTORED", "ESC-01")],
)
def test_report_event_exposes_resource_restoration_kinds(monkeypatch, kind, ref):
    seen = {}

    async def fake_call(_ctx, method, path, **kwargs):
        seen.update(method=method, path=path, **kwargs)
        return {"applied": False}

    monkeypatch.setattr(mcp_server, "call", fake_call)
    asyncio.run(mcp_server.report_event("2027-01-04", kind, None, ref))
    Event(service_date=date(2027, 1, 4), kind=kind, ref=ref)

    assert seen == {
        "method": "POST",
        "path": "/disruptions",
        "json": {"service_date": "2027-01-04", "kind": kind, "ref": ref},
    }


def test_job_status_waits_for_terminal_result(monkeypatch):
    responses = iter([{"status": "RUNNING"}, {"status": "DONE", "result": {}}])

    async def fake_call(_ctx, _method, _path, **_kwargs):
        return next(responses)

    monkeypatch.setattr(mcp_server, "call", fake_call)
    monkeypatch.setattr(mcp_server, "settings", lambda: {
        "agent": {"job_status_wait_seconds": 0.1, "job_status_poll_seconds": 0.01},
    })

    assert asyncio.run(mcp_server.job_status(17, None)) == {
        "status": "DONE", "result": {},
    }
