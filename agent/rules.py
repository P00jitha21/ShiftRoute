from langchain_core.messages import HumanMessage, ToolMessage, trim_messages

from backend.settings import settings


def needs_approval(call: dict, allowed_tools: set[str] | None = None) -> bool:
    if allowed_tools is not None and call["name"] not in allowed_tools:
        return False
    config = settings()["agent"]
    if call["name"] in config["approval_tools"]:
        return True
    conditions = config["approval_when"].get(call["name"])
    if not conditions:
        return False
    return all(call["args"].get(key) in values for key, values in conditions.items())


def rejections(calls: list, allowed_tools: set[str] | None = None) -> list:
    """Every tool call in a message needs a reply, including read-only ones."""
    return [ToolMessage(
        "The user rejected this. Nothing changed."
        if needs_approval(c, allowed_tools)
        else "Not run because another action in the same request was rejected.",
        tool_call_id=c["id"]) for c in calls]


def tools_for(role: str, tools: list) -> list:
    hidden = set(settings()["agent"]["hidden_tools"].get(role, []))
    return [tool for tool in tools if tool.name not in hidden]


def recent(messages: list) -> list:
    trimmed = trim_messages(
        messages,
        strategy="last",
        token_counter=len,
        max_tokens=settings()["agent"]["history_messages"],
        start_on="human",
    )
    if trimmed:
        return trimmed
    # One turn is longer than the limit: keep that whole turn.
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            return messages[index:]
    return messages