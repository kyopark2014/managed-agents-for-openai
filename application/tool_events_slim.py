"""Pass-through slim helper (compat with agent-skills UI)."""

from __future__ import annotations

from typing import Any


def slim_tool_events(events: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return list(events or [])
