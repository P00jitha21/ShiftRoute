from types import SimpleNamespace

from agent.rules import needs_approval, tools_for


def call(name, **args):
    return {"name": name, "args": args}


def test_writes_need_approval():
    assert needs_approval(call("report_event"))
    assert needs_approval(call("start_job", kind="PLAN"))


def test_reads_do_not():
    assert not needs_approval(call("check_safety"))
    assert not needs_approval(call("start_job", kind="COMPARE"))


def test_high_priority_ticket_does_not_wait_for_approval():
    assert not needs_approval(call("raise_ticket", priority="HIGH"))
    assert needs_approval(call("raise_ticket", priority="NORMAL"))
    assert needs_approval(call("raise_ticket"))


def test_approval_is_limited_to_tools_available_for_the_role():
    assert not needs_approval(
        call("start_job", kind="PLAN"), {"check_safety"})


def test_night_desk_cannot_start_jobs():
    tools = [SimpleNamespace(name="start_job"), SimpleNamespace(name="check_safety")]
    assert [t.name for t in tools_for("night_desk", tools)] == ["check_safety"]