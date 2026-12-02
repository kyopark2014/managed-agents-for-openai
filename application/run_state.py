"""Task run status without LangGraph checkpoints."""

from __future__ import annotations

from typing import Any

from application import run_registry
from application import task_store


def query_task_run(task_id: str, user_id: str) -> dict[str, Any]:
    task = task_store.get_task(task_id, user_id)
    if not task:
        return {"active": False, "status": "missing"}

    live = run_registry.get(task_id)
    if live and live.get("status") == "running":
        return {
            "active": True,
            "status": "running",
            "draft": live.get("content") or "",
            "tool_events": live.get("tool_events") or [],
        }

    messages = task_store.list_messages(task_id, user_id)
    if messages and messages[-1].get("role") == "user":
        return {"active": False, "status": "idle"}
    return {"active": False, "status": "complete"}
