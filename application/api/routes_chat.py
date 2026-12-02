"""SSE chat endpoint wired to Bedrock Managed Agents for OpenAI."""

from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
from typing import Any, Generator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from application import chat
from application import run_cancel
from application import run_registry
from application import task_store
from application.api.routes_auth import require_user_id
from application.notification_queue import QueueNotificationSink
from application.runtime_mode import run_agent
from application.task_store_persistence import flush_persist

logger = logging.getLogger("routes_chat")
router = APIRouter(prefix="/api/tasks", tags=["chat"])

SSE_HEARTBEAT_INTERVAL_SECONDS = 15
AGENT_STREAM_TIMEOUT_SECONDS = 3600
AGENT_STREAM_MAX_SECONDS = 14400
DEFAULT_IMAGE_PROMPT = "첨부한 이미지를 분석해주세요."
DEFAULT_FILE_PROMPT = "첨부한 파일을 분석해주세요."

_TOOL_INPUT_RE = re.compile(r"^Tool: (.+?), Input:\s*(.*)$", re.DOTALL)
_TOOL_RESULT_RE = re.compile(r"^Tool Result: (.+)$", re.DOTALL)


class ChatRequest(BaseModel):
    prompt: str = ""
    files: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_prompt_or_files(self):
        if not self.prompt.strip() and not self.files:
            raise ValueError("prompt or files is required")
        return self


def _sse_event(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _sse_keepalive() -> str:
    return ": keepalive\n\n"


def _parse_tool_input(raw_input: str) -> Any:
    stripped = raw_input.strip()
    if not stripped:
        return {}
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return raw_input


def _map_sink_event(event: dict[str, Any]) -> dict[str, Any] | None:
    event_type = event.get("type")
    data = event.get("data", "")
    if event_type == "markdown":
        return {"type": "token", "data": data}
    if event_type == "text_segment":
        return {"type": "text", "data": data}
    if event_type == "info":
        tool_match = _TOOL_INPUT_RE.match(str(data))
        if tool_match:
            tool_name = tool_match.group(1)
            return {
                "type": "tool",
                "tool": tool_name,
                "input": _parse_tool_input(tool_match.group(2)),
                "toolUseId": event.get("toolUseId", tool_name),
                "mcpServer": event.get("mcpServer"),
                "skillName": event.get("skillName"),
            }
        result_match = _TOOL_RESULT_RE.match(str(data))
        if result_match:
            tool_use_id = str(event.get("toolUseId") or "")
            base_id = (
                tool_use_id[: -len(":result")]
                if tool_use_id.endswith(":result")
                else tool_use_id
            )
            return {
                "type": "tool_result",
                "toolUseId": tool_use_id or base_id,
                "data": result_match.group(1),
                "tool": event.get("tool") or "tool",
                "mcpServer": event.get("mcpServer"),
                "skillName": event.get("skillName"),
            }
        return {"type": "info", "data": data}
    return event


def _run_agent_thread(
    *,
    task_id: str,
    prompt: str,
    user_id: str,
    mcp_servers: list,
    model_name: str,
    skill_list: list,
    guardrail_enabled: bool,
    llm_gateway_enabled: bool,
    memory_enabled: bool,
    runtime_session_id: str,
    files: list,
    message_queue: queue.Queue,
    result_holder: dict[str, Any],
) -> None:
    sink = QueueNotificationSink(message_queue)
    run_registry.mark_running(task_id, user_id)
    run_cancel.clear(task_id)
    run_cancel.clear(runtime_session_id)
    try:
        response, image_url = run_agent(
            prompt=prompt,
            user_id=user_id,
            mcp_servers=mcp_servers,
            model_name=model_name,
            runtime_session_id=runtime_session_id,
            notification_queue=sink,
            skill_list=skill_list,
            guardrail_enabled=guardrail_enabled,
            llm_gateway_enabled=llm_gateway_enabled,
            memory_enabled=memory_enabled,
            files=files,
        )
        result_holder["content"] = response
        result_holder["images"] = image_url or []
        run_registry.mark_done(
            task_id, content=response, images=image_url or []
        )
    except Exception as exc:
        logger.exception("Agent run failed")
        result_holder["error"] = str(exc)
        if run_cancel.is_cancelled(task_id) or run_cancel.is_cancelled(
            runtime_session_id
        ):
            result_holder["cancelled"] = True
        run_registry.mark_done(task_id, error=str(exc))
    finally:
        message_queue.put(None)


@router.post("/{task_id}/chat")
def chat_stream(task_id: str, body: ChatRequest, request: Request):
    user_id = require_user_id(request)
    task = task_store.get_task_refreshing(task_id, user_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    files = [url.strip() for url in (body.files or []) if url and url.strip()]
    prompt = body.prompt.strip()
    if not prompt and files:
        prompt = DEFAULT_FILE_PROMPT

    chat.update(
        userId=user_id,
        modelName=task["model_name"],
        debugMode="Enable",
        guardrailEnabled=task["guardrail_enabled"],
        llmGatewayEnabled=False,
        memoryEnabled=task["memory_enabled"],
    )
    task_store.add_message(task_id, "user", prompt, user_id=user_id, images=files)

    message_queue: queue.Queue = queue.Queue()
    result_holder: dict[str, Any] = {"content": "", "images": []}
    runtime_session_id = task.get("runtime_session_id") or task_id

    worker = threading.Thread(
        target=_run_agent_thread,
        kwargs={
            "task_id": task_id,
            "prompt": prompt,
            "user_id": user_id,
            "mcp_servers": task["mcp_servers"],
            "model_name": task["model_name"],
            "skill_list": task["skills"],
            "guardrail_enabled": task["guardrail_enabled"],
            "llm_gateway_enabled": False,
            "memory_enabled": task["memory_enabled"],
            "runtime_session_id": runtime_session_id,
            "files": files,
            "message_queue": message_queue,
            "result_holder": result_holder,
        },
        daemon=True,
    )
    worker.start()

    def event_generator() -> Generator[str, None, None]:
        tool_events: list[dict[str, Any]] = []
        streamed_text = ""
        try:
            started_at = time.monotonic()
            deadline = started_at + AGENT_STREAM_TIMEOUT_SECONDS
            max_deadline = started_at + AGENT_STREAM_MAX_SECONDS
            while True:
                now = time.monotonic()
                remaining = min(max_deadline - now, deadline - now)
                if remaining <= 0:
                    error_text = "Agent timeout"
                    task_store.add_message(
                        task_id, "assistant", f"Error: {error_text}", user_id=user_id
                    )
                    yield _sse_event({"type": "error", "data": error_text})
                    yield _sse_event(
                        {"type": "done", "content": f"Error: {error_text}", "images": []}
                    )
                    return

                try:
                    item = message_queue.get(
                        timeout=min(SSE_HEARTBEAT_INTERVAL_SECONDS, remaining)
                    )
                except queue.Empty:
                    yield _sse_keepalive()
                    continue

                if item is None:
                    break

                deadline = time.monotonic() + AGENT_STREAM_TIMEOUT_SECONDS
                if isinstance(item, dict) and item.get("type") == "ping":
                    continue

                mapped = _map_sink_event(item) if isinstance(item, dict) else None
                if not mapped:
                    continue
                if mapped["type"] == "token":
                    streamed_text = str(mapped.get("data") or "")
                    yield _sse_event(mapped)
                    task_store.upsert_streaming_message(
                        task_id,
                        user_id,
                        streamed_text,
                        tool_events=tool_events,
                    )
                elif mapped["type"] in ("tool", "tool_result", "info", "text"):
                    tool_events.append(mapped)
                    yield _sse_event(mapped)

            if "error" in result_holder:
                error_text = f"Error: {result_holder['error']}"
                task_store.add_message(task_id, "assistant", error_text, user_id=user_id)
                yield _sse_event({"type": "error", "data": result_holder["error"]})
                yield _sse_event({"type": "done", "content": error_text, "images": []})
                return

            final_content = (
                result_holder.get("content") or streamed_text or ""
            ).strip()
            images = list(result_holder.get("images") or [])
            if result_holder.get("cancelled") or run_cancel.is_cancelled(task_id):
                yield _sse_event(
                    {
                        "type": "done",
                        "content": final_content,
                        "images": images,
                        "tool_events": tool_events,
                        "cancelled": True,
                    }
                )
                return

            task_store.add_message(
                task_id,
                "assistant",
                final_content,
                user_id=user_id,
                images=images,
                tool_events=tool_events,
            )
            yield _sse_event(
                {
                    "type": "done",
                    "content": final_content,
                    "images": images,
                    "tool_events": tool_events,
                }
            )
        finally:
            flush_persist(user_id)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
