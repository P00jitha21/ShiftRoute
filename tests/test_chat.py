import asyncio
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import backend.api.chat as chat_api


def _auth():
    return SimpleNamespace(credentials="token")


def _user():
    return SimpleNamespace(username="admin", role="admin")


def test_chat_uses_interrupts_instead_of_any_pending_graph_node(monkeypatch):
    class Graph:
        async def aget_state(self, _config):
            return SimpleNamespace(interrupts=[], values={"messages": []},
                                   next=("tools",))

        async def ainvoke(self, _payload, _config):
            return {"messages": [SimpleNamespace(content="The plan is ready.")]}

    async def build_graph(*_args):
        return Graph()

    monkeypatch.setattr(chat_api, "build_graph", build_graph)
    monkeypatch.setattr(chat_api, "stored_pii_values", lambda: [])

    result = asyncio.run(chat_api.chat(
        chat_api.ChatIn(thread_id="thread", message="Plan today."),
        _user(), _auth(),
    ))

    assert result == {"reply": "The plan is ready.", "pending": None}


def test_chat_failure_reports_uncertain_side_effect_and_does_not_repeat(monkeypatch):
    tool_call = {"id": "call-1", "name": "report_event", "args": {}}
    latest = SimpleNamespace(
        interrupts=[],
        values={"messages": [
            HumanMessage(content="Record an absence."),
            AIMessage(content="", tool_calls=[tool_call]),
            ToolMessage(content="Tool failed.", tool_call_id="call-1",
                        status="error"),
        ]},
        next=("agent",),
    )

    class Graph:
        def __init__(self):
            self.reads = 0

        async def aget_state(self, _config):
            self.reads += 1
            if self.reads == 1:
                return SimpleNamespace(
                    interrupts=[], values={"messages": []}, next=())
            return latest

        async def ainvoke(self, _payload, _config):
            raise RuntimeError("model failed after tool call")

    async def build_graph(*_args):
        return Graph()

    monkeypatch.setattr(chat_api, "build_graph", build_graph)
    monkeypatch.setattr(chat_api, "stored_pii_values", lambda: [])

    result = asyncio.run(chat_api.chat(
        chat_api.ChatIn(thread_id="thread", message="Record an absence."),
        _user(), _auth(),
    ))

    assert "may have happened" in result["reply"]
    assert result["pending"] is None


def test_chat_history_restores_visible_turns_and_pending_approval(monkeypatch):
    class Graph:
        async def aget_state(self, _config):
            return SimpleNamespace(
                values={"messages": [
                    HumanMessage(content="Update my status."),
                    AIMessage(content="", tool_calls=[{
                        "id": "call-1", "name": "set_my_status", "args": {},
                    }]),
                    ToolMessage(content="not displayed", tool_call_id="call-1"),
                    AIMessage(content="Approval is required."),
                ]},
                interrupts=[SimpleNamespace(value=[{
                    "tool": "set_my_status", "args": {},
                }])],
            )

    async def build_graph(*_args):
        return Graph()

    monkeypatch.setattr(chat_api, "build_graph", build_graph)

    result = asyncio.run(chat_api.chat_history("thread", _user(), _auth()))

    assert result == {
        "messages": [
            {"role": "user", "content": "Update my status."},
            {"role": "assistant", "content": "Approval is required."},
        ],
        "pending": [{"tool": "set_my_status", "args": {}}],
    }
