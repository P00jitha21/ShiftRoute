"""LangGraph agent with human approval before any data change."""
import os
from contextlib import asynccontextmanager
from typing import Literal

from dotenv import load_dotenv
from langchain_core.messages import SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command, interrupt

from agent.prompts import build_prompt
from backend.settings import ROOT, settings
from agent.rules import needs_approval, recent, rejections, tools_for

_checkpointer = MemorySaver()


@asynccontextmanager
async def persistent_checkpointer():
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    path = ROOT / "data" / "chat-checkpoints.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    global _checkpointer
    previous = _checkpointer
    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        _checkpointer = saver
        try:
            yield
        finally:
            _checkpointer = previous


async def delete_thread(thread_id: str) -> None:
    await _checkpointer.adelete_thread(thread_id)


async def build_graph(role: str, token: str):
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_openai import AzureChatOpenAI

    load_dotenv(ROOT / ".env")
    agent_config = settings()["agent"]
    mcp_ports = settings().get("mcp", {}).get("ports", {})
    port = int(mcp_ports.get("employee", 8102)) if role == "employee" \
        else int(mcp_ports.get("admin", 8101))
    client = MultiServerMCPClient({"shiftroute": {
        "transport": "streamable_http",
        "url": f"http://127.0.0.1:{port}/mcp",
        "headers": {"Authorization": f"Bearer {token}"}}})
    tools = await client.get_tools()
    tools = tools_for(role, tools)
    model = AzureChatOpenAI(
        azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
        api_key=os.environ["AZURE_OPENAI_API_KEY"],
        azure_deployment=os.environ["AZURE_OPENAI_DEPLOYMENT"],
        api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21"),
        temperature=agent_config["temperature"],
        max_tokens=agent_config["max_tokens"],
        timeout=float(agent_config.get("model_timeout_seconds", 60)),
        max_retries=int(agent_config.get("model_retries", 2))).bind_tools(tools)
    allowed_tools = {tool.name for tool in tools}
    prompt = SystemMessage(build_prompt(role))

    async def agent(state: MessagesState):
        return {"messages": [await model.ainvoke([prompt, *recent(state["messages"])])]}

    def route(state: MessagesState):
        calls = state["messages"][-1].tool_calls
        if not calls:
            return END
        return ("approval" if any(needs_approval(c, allowed_tools) for c in calls)
                else "tools")

    def approval(state: MessagesState) -> Command[Literal["tools", "agent"]]:
        calls = state["messages"][-1].tool_calls
        pending = [{"tool": c["name"], "args": c["args"]} for c in calls
                   if needs_approval(c, allowed_tools)]
        if interrupt(pending):
            return Command(goto="tools")
        return Command(goto="agent", update={
            "messages": rejections(calls, allowed_tools)})

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(tools))
    graph.add_node("approval", approval)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route, ["tools", "approval", END])
    graph.add_edge("tools", "agent")
    return graph.compile(checkpointer=_checkpointer)