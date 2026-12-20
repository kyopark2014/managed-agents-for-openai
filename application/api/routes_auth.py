"""Session auth — local User ID (loopback bypass)."""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from application import utils

logger = logging.getLogger("routes_auth")
router = APIRouter(prefix="/api/session", tags=["session"])
SESSION_COOKIE = "agent_user_id"


class SessionRequest(BaseModel):
    credential: str | None = None
    access_token: str | None = None
    user_id: str | None = Field(default=None, min_length=1, max_length=128)


class SessionResponse(BaseModel):
    user_id: str
    name: str | None = None
    picture: str | None = None
    llm_gateway_ready: bool = False
    knowledge_graph_enabled: bool = False
    graph_pattern: str = "pattern1"


class SessionSettingsPatch(BaseModel):
    knowledge_graph_enabled: bool | None = None
    graph_pattern: str | None = None


def is_loopback_request(request: Request) -> bool:
    host = (request.headers.get("host") or "").split("%")[0]
    hostname = host.split(":")[0].strip().lower().strip("[]")
    return hostname in {"localhost", "127.0.0.1", "::1"}


def local_auth_bypass_enabled(request: Request | None = None) -> bool:
    cfg = utils.load_config()
    if cfg.get("local_auth_bypass") is True:
        return True
    if os.environ.get("ALLOW_LOCAL_AUTH_BYPASS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return True
    # The request Host header is client-controlled and is never consulted: a
    # forged ``Host: localhost`` must not enable the bypass.
    return False


def _llm_gateway_ready() -> bool:
    return False


def require_user_id(request: Request) -> str:
    user_id = (request.cookies.get(SESSION_COOKIE) or "").strip()
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user_id


def get_optional_user_id(request: Request) -> str | None:
    user_id = (request.cookies.get(SESSION_COOKIE) or "").strip()
    return user_id or None


def _kick_graph_job(user_id: str) -> None:
    _ = user_id


@router.get("")
def get_session(request: Request) -> SessionResponse | dict:
    user_id = get_optional_user_id(request)
    if not user_id:
        return {}
    return SessionResponse(
        user_id=user_id,
        llm_gateway_ready=_llm_gateway_ready(),
        knowledge_graph_enabled=utils.is_knowledge_graph_enabled(user_id),
        graph_pattern=utils.get_graph_pattern(user_id),
    )


@router.post("")
def set_session(body: SessionRequest, request: Request, response: Response):
    if body.user_id and local_auth_bypass_enabled(request):
        user_id = body.user_id.strip()
        response.set_cookie(
            SESSION_COOKIE,
            user_id,
            httponly=True,
            samesite="lax",
            max_age=60 * 60 * 24 * 30,
        )
        return SessionResponse(
            user_id=user_id,
            llm_gateway_ready=_llm_gateway_ready(),
            knowledge_graph_enabled=utils.is_knowledge_graph_enabled(user_id),
            graph_pattern=utils.get_graph_pattern(user_id),
        )
    raise HTTPException(
        status_code=400,
        detail="Local auth only. Send user_id from localhost, or set local_auth_bypass.",
    )


@router.delete("")
def clear_session(response: Response):
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@router.patch("")
def patch_session(body: SessionSettingsPatch, request: Request):
    user_id = require_user_id(request)
    updates = {}
    if body.knowledge_graph_enabled is not None:
        updates["knowledge_graph_enabled"] = body.knowledge_graph_enabled
    if body.graph_pattern is not None:
        updates["graph_pattern"] = body.graph_pattern
    if updates:
        utils.save_user_settings(user_id, **updates)
    return SessionResponse(
        user_id=user_id,
        llm_gateway_ready=_llm_gateway_ready(),
        knowledge_graph_enabled=utils.is_knowledge_graph_enabled(user_id),
        graph_pattern=utils.get_graph_pattern(user_id),
    )
