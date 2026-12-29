"""Chat endpoint: send a message, or approve or reject a paused action."""
import asyncio
import logging
import threading
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command
from pydantic import BaseModel, Field

from agent.graph import build_graph, delete_thread
from backend.api.assistant import mask, stored_pii_values
from backend.api.security import bearer, record_chat_thread, require
from backend.settings import settings

router = APIRouter(tags=["chat"])
log = logging.getLogger("shiftroute.chat")
_thread_locks: dict[str, tuple[asyncio.Lock, int]] = {}
_thread_locks_guard = threading.Lock()


class ChatIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=60)
    message: str | None = Field(default=None, max_length=1000)
    approve: bool | None = None


@asynccontextmanager
async def _locked_thread(thread_id: str):
    with _thread_locks_guard:
        lock, references = _thread_locks.get(thread_id, (asyncio.Lock(), 0))
        _thread_locks[thread_id] = (lock, references + 1)
    try:
        async with lock:
            yield
    finally:
        with _thread_locks_guard:
            lock, references = _thread_locks[thread_id]
            if references == 1:
                del _thread_locks[thread_id]
            else:
                _thread_locks[thread_id] = (lock, references - 1)


def _unanswered_calls(messages: list) -> list[tuple[str, str]]:
    calls = {}
    answered = set()
    for message in messages:
        for call in getattr(message, "tool_calls", []):
            if call.get("id"):
                calls[call["id"]] = call["name"]
        if isinstance(message, ToolMessage):
            answered.add(message.tool_call_id)
    return [(call_id, name) for call_id, name in calls.items()
            if call_id not in answered]


async def _close_unanswered_calls(graph, config: dict, snapshot) -> None:
    messages = snapshot.values.get("messages", [])
    unanswered = _unanswered_calls(messages)
    if not unanswered:
        return
    await graph.aupdate_state(
        config,
        {"messages": [
            ToolMessage(
                content=("The tool result was not confirmed. Check the relevant "
                         "record before retrying."),
                tool_call_id=call_id,
                status="error",
            )
            for call_id, _ in unanswered
        ]},
        as_node="tools",
    )


def _may_have_run_action(messages: list, start: int, pending_names: set[str],
                         tools_pending: bool) -> bool:
    agent_config = settings()["agent"]
    mutating = set(agent_config["approval_tools"]) | set(agent_config["approval_when"])
    calls = {
        call["id"]: call["name"]
        for message in messages[start:]
        for call in getattr(message, "tool_calls", [])
        if call.get("id")
    }
    return any(name in mutating for name in pending_names) or (
        tools_pending and any(name in mutating for name in calls.values())
    ) or any(
        isinstance(message, ToolMessage)
        and calls.get(message.tool_call_id) in mutating
        for message in messages
    )


@router.get("/chat")
async def chat_history(thread_id: str = Query(min_length=1, max_length=60),
                       user=Depends(require("admin", "night_desk", "employee")),
                       credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    scoped_thread_id = f"{user.username}:{thread_id}"
    _remember_thread(user, scoped_thread_id)
    config = {"configurable": {"thread_id": scoped_thread_id}}
    async with _locked_thread(scoped_thread_id):
        try:
            graph = await build_graph(user.role, credentials.credentials)
            snapshot = await graph.aget_state(config)
        except Exception:
            log.exception("Could not recover assistant conversation")
            raise HTTPException(503, "This chat could not be recovered")
    history = [
        {"role": "user" if isinstance(message, HumanMessage) else "assistant",
         "content": message.content}
        for message in snapshot.values.get("messages", [])
        if isinstance(message, (HumanMessage, AIMessage))
        and not getattr(message, "tool_calls", [])
        and isinstance(message.content, str) and message.content.strip()
    ]
    pending = snapshot.interrupts[0].value if snapshot.interrupts else None
    return {"messages": history, "pending": pending}


def _remember_thread(user, scoped_thread_id: str) -> None:
    """Track which chat threads belong to this session, so signing out can
    delete them when auth.chat_threads_on_logout says so (gap 3)."""
    session_id = getattr(user, "session_id", None)
    if session_id:
        try:
            record_chat_thread(session_id, scoped_thread_id)
        except Exception:
            log.debug("Could not record chat thread on the session", exc_info=True)


@router.post("/chat")
async def chat(body: ChatIn, user=Depends(require("admin", "night_desk", "employee")),
               credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    thread_id = f"{user.username}:{body.thread_id}"
    _remember_thread(user, thread_id)
    config = {"configurable": {"thread_id": thread_id},
              "recursion_limit": int(settings().get("agent", {}).get(
                  "recursion_limit", 20))}
    async with _locked_thread(thread_id):
        graph = None
        pending_names: set[str] = set()
        start = 0
        tools_pending = False
        try:
            graph = await build_graph(user.role, credentials.credentials)
            snapshot = await graph.aget_state(config)
            waiting = bool(snapshot.interrupts)
            messages = snapshot.values.get("messages", [])
            start = len(messages)
            if body.approve is not None:
                if not waiting:
                    raise HTTPException(409, "Nothing is waiting for approval")
                pending = messages[-1].tool_calls if messages else []
                pending_names = {call["name"] for call in pending}
                payload = Command(resume=body.approve)
            else:
                if waiting:
                    raise HTTPException(409, "Approve or reject the pending action first")
                if not body.message:
                    raise HTTPException(422, "Message is empty")
                payload = {"messages": [{"role": "user", "content": mask(
                    body.message, stored_pii_values())}]}
            result = await graph.ainvoke(payload, config)
        except HTTPException:
            raise
        except KeyError as missing:
            raise HTTPException(503, f"Assistant is not configured: {missing} is missing")
        except Exception as error:
            log.exception("Assistant failed")
            error_text = str(error)
            if "404" in error_text or "Resource not found" in error_text:
                return {
                    "reply": ("The AI assistant is temporarily unavailable because the "
                              "configured Azure OpenAI deployment could not be found. "
                              "Transport, roster, plan and ticket operations remain "
                              "available through the normal screens."),
                    "pending": None,
                }
            latest = None
            if graph is not None:
                try:
                    latest = await graph.aget_state(config)
                    if not latest.interrupts:
                        tools_pending = "tools" in latest.next
                        await _close_unanswered_calls(graph, config, latest)
                        latest = await graph.aget_state(config)
                except Exception:
                    log.exception("Could not recover failed assistant state")
            if latest is not None and _may_have_run_action(
                    latest.values.get("messages", []), start,
                    pending_names, tools_pending):
                return {
                    "reply": ("I couldn't confirm the result. The requested action may "
                              "have happened; check its status or your tickets before "
                              "trying again."),
                    "pending": None,
                }
            raise HTTPException(
                502, "The assistant could not finish this reply. You can continue the chat."
            )
        if result.get("__interrupt__"):
            return {"reply": None, "pending": result["__interrupt__"][0].value}
        return {"reply": result["messages"][-1].content, "pending": None}


@router.delete("/chat")
async def clear_chat(thread_id: str = Query(min_length=1, max_length=60),
                     user=Depends(require(
        "admin", "night_desk", "employee"))):
    scoped_thread_id = f"{user.username}:{thread_id}"
    async with _locked_thread(scoped_thread_id):
        try:
            await delete_thread(scoped_thread_id)
        except Exception:
            log.exception("Could not clear chat thread")
            raise HTTPException(503, "This chat could not be cleared")
    return {"cleared": True}