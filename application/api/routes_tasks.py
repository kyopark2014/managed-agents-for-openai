"""Task CRUD for the local UI."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from application import bma_agent
from application import run_cancel
from application import task_store
from application import utils
from application.api.routes_auth import require_user_id
from application.run_state import query_task_run
from application.task_store_persistence import flush_persist

logger = logging.getLogger("routes_tasks")
router = APIRouter(prefix="/api/tasks", tags=["tasks"])


class TaskCreate(BaseModel):
    model_name: str | None = None
    skills: list[str] | None = None
    mcp_servers: list[str] | None = None
    guardrail_enabled: bool | None = None
    llm_gateway_enabled: bool | None = None
    memory_enabled: bool | None = None
    title: str = "New task"


class TaskPatch(BaseModel):
    title: str | None = None
    model_name: str | None = None
    skills: list[str] | None = None
    mcp_servers: list[str] | None = None
    guardrail_enabled: bool | None = None
    llm_gateway_enabled: bool | None = None
    memory_enabled: bool | None = None
    pinned: bool | None = None


class MessageCreate(BaseModel):
    role: str = "assistant"
    content: str = ""
    images: list[str] = Field(default_factory=list)
    tool_events: list[dict] = Field(default_factory=list)


def _resolve_tool_defaults(user_id: str, skills, mcp_servers):
    d_skills, d_mcp = utils.get_user_tool_defaults(user_id)
    available_skills = utils.load_capability_list("skills.list")
    available_mcp = utils.load_capability_list("mcp.list")
    resolved_skills = skills if skills is not None else d_skills
    resolved_mcp = mcp_servers if mcp_servers is not None else d_mcp
    return (
        utils.filter_to_available(resolved_skills, available_skills)
        if available_skills
        else resolved_skills,
        utils.filter_to_available(resolved_mcp, available_mcp)
        if available_mcp
        else resolved_mcp,
    )


@router.get("")
def list_tasks(request: Request, limit: int = 100):
    user_id = require_user_id(request)
    return {"tasks": task_store.list_tasks(user_id, limit=limit)}


@router.get("/search")
def search_tasks(request: Request, q: str = "", limit: int = 50):
    user_id = require_user_id(request)
    query = (q or "").strip()
    if not query:
        return {"tasks": []}
    return {"tasks": task_store.search_tasks(user_id, query, limit=limit)}


@router.post("")
def create_task(body: TaskCreate, request: Request):
    user_id = require_user_id(request)
    flags = utils.get_user_task_feature_flags(user_id)
    skills, mcp_servers = _resolve_tool_defaults(user_id, body.skills, body.mcp_servers)
    preferred = utils.get_user_preferred_model(user_id)
    task = task_store.create_task(
        user_id=user_id,
        title=body.title,
        model_name=body.model_name or preferred or "GPT 6.1 Sol",
        skills=skills,
        mcp_servers=mcp_servers,
        guardrail_enabled=(
            flags["guardrail_enabled"]
            if body.guardrail_enabled is None
            else body.guardrail_enabled
        ),
        llm_gateway_enabled=False,
        memory_enabled=(
            flags["memory_enabled"]
            if body.memory_enabled is None
            else body.memory_enabled
        ),
    )
    flush_persist(user_id)
    return task


@router.patch("/{task_id}")
def patch_task(task_id: str, body: TaskPatch, request: Request):
    user_id = require_user_id(request)
    fields = body.model_dump(exclude_none=True)
    if "llm_gateway_enabled" in fields:
        fields["llm_gateway_enabled"] = False
    if "skills" in fields:
        available_skills = utils.load_capability_list("skills.list")
        if available_skills:
            fields["skills"] = utils.filter_to_available(
                fields["skills"], available_skills
            )
    if "mcp_servers" in fields:
        available_mcp = utils.load_capability_list("mcp.list")
        if available_mcp:
            fields["mcp_servers"] = utils.filter_to_available(
                fields["mcp_servers"], available_mcp
            )
    task = task_store.update_task(task_id, user_id, **fields)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if body.skills is not None or body.mcp_servers is not None:
        utils.save_user_tool_defaults(
            user_id,
            skills=fields.get("skills", body.skills),
            mcp_servers=fields.get("mcp_servers", body.mcp_servers),
        )
    if body.model_name or body.guardrail_enabled is not None or body.memory_enabled is not None:
        utils.save_user_task_feature_flags(
            user_id,
            model_name=body.model_name,
            guardrail_enabled=body.guardrail_enabled,
            memory_enabled=body.memory_enabled,
        )
    flush_persist(user_id)
    return task


@router.delete("/{task_id}")
def delete_task(task_id: str, request: Request):
    user_id = require_user_id(request)
    task = task_store.get_task(task_id, user_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    runtime_session_id = task.get("runtime_session_id") or task_id
    bma_agent.release_bound_session(runtime_session_id)
    if runtime_session_id != task_id:
        bma_agent.release_bound_session(task_id)
    if not task_store.delete_task(task_id, user_id):
        raise HTTPException(status_code=404, detail="Task not found")
    flush_persist(user_id)
    return {"ok": True}


@router.get("/{task_id}/messages")
def get_messages(task_id: str, request: Request):
    user_id = require_user_id(request)
    if not task_store.get_task(task_id, user_id):
        raise HTTPException(status_code=404, detail="Task not found")
    return {"messages": task_store.list_messages(task_id, user_id)}


@router.post("/{task_id}/messages")
def add_message(task_id: str, body: MessageCreate, request: Request):
    user_id = require_user_id(request)
    if not task_store.get_task(task_id, user_id):
        raise HTTPException(status_code=404, detail="Task not found")
    msg = task_store.add_message(
        task_id,
        body.role,
        body.content,
        user_id=user_id,
        images=body.images,
        tool_events=body.tool_events,
    )
    flush_persist(user_id)
    return msg


@router.get("/{task_id}/run")
def get_run(task_id: str, request: Request):
    user_id = require_user_id(request)
    return query_task_run(task_id, user_id)


@router.post("/{task_id}/cancel")
def cancel_run(task_id: str, request: Request):
    user_id = require_user_id(request)
    task = task_store.get_task(task_id, user_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    run_cancel.request_cancel(task_id)
    runtime_session_id = task.get("runtime_session_id") or task_id
    run_cancel.request_cancel(runtime_session_id)
    return {"ok": True}
