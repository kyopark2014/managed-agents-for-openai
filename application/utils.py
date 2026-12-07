"""Slim config/settings helpers for the local UI."""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata

logger = logging.getLogger("utils")

workingDir = os.path.dirname(os.path.abspath(__file__))
config_path = os.path.join(workingDir, "config.json")
favorite_tools_path = os.path.join(workingDir, "favorite_tools.json")
SESSION_STORAGE_DIR = os.environ.get(
    "SESSION_STORAGE_DIR",
    os.path.join(workingDir, ".session_storage"),
)


def sanitize_user_path_segment(user_id: str | None) -> str | None:
    if not user_id or not str(user_id).strip():
        return None
    raw = unicodedata.normalize("NFC", str(user_id).strip())
    if "@" in raw:
        raw = raw.split("@", 1)[0].strip()
    cleaned = re.sub(r"[^\w.@+-]+", "_", raw, flags=re.UNICODE)
    cleaned = cleaned.strip("._")[:128]
    return cleaned or None


def get_user_db_path(user_id: str | None) -> str:
    """Durable per-user DB: {SESSION_STORAGE_DIR}/{user_id}/{user_id}.db."""
    segment = sanitize_user_path_segment(user_id) or "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, f"{segment}.db")


def get_user_settings_path(user_id: str | None) -> str:
    segment = sanitize_user_path_segment(user_id) or "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "settings.json")


def _normalize_string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str) and v.strip()]


def load_capability_list(filename: str) -> list[str]:
    """Read non-comment lines from application/{skills,mcp}.list."""
    path = os.path.join(workingDir, filename)
    try:
        with open(path, encoding="utf-8") as f:
            return [
                line.strip()
                for line in f
                if line.strip() and not line.strip().startswith("#")
            ]
    except FileNotFoundError:
        return []


def filter_to_available(names: list[str] | None, available: list[str]) -> list[str]:
    """Keep order of `names` but drop entries not present in `available`."""
    allowed = {n for n in available if isinstance(n, str) and n.strip()}
    out: list[str] = []
    seen: set[str] = set()
    for name in names or []:
        if not isinstance(name, str):
            continue
        value = name.strip()
        if value and value in allowed and value not in seen:
            out.append(value)
            seen.add(value)
    return out


def load_user_settings(user_id: str | None) -> dict[str, object]:
    path = get_user_settings_path(user_id)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        logger.warning("Failed to load user settings: %s", exc)
        return {}


def save_user_settings(user_id: str | None, **updates: object) -> dict[str, object]:
    current = load_user_settings(user_id)
    current.update(updates)
    path = get_user_settings_path(user_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(current, f, ensure_ascii=False, indent=2)
    return current


def load_config() -> dict:
    try:
        with open(config_path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.error("Error loading config: %s", exc)
        return {}


def save_config(config: dict) -> None:
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def load_favorite_tools() -> dict[str, list[str]]:
    fallback = {"MCP": [], "SKILL": []}
    try:
        with open(favorite_tools_path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return fallback
    except Exception:
        return fallback
    if not isinstance(data, dict):
        return fallback
    return {
        "MCP": _normalize_string_list(data.get("MCP")),
        "SKILL": _normalize_string_list(data.get("SKILL")),
    }


def get_initial_tool_defaults() -> tuple[list[str], list[str]]:
    favorites = load_favorite_tools()
    return favorites.get("SKILL") or [], favorites.get("MCP") or []


def get_user_tool_defaults(user_id: str | None) -> tuple[list[str], list[str]]:
    fav_skills, fav_mcp = get_initial_tool_defaults()
    settings = load_user_settings(user_id)
    skills = settings.get("skills")
    mcp_servers = settings.get("mcp_servers")
    available_skills = load_capability_list("skills.list")
    available_mcp = load_capability_list("mcp.list")
    raw_skills = list(skills) if isinstance(skills, list) else fav_skills
    raw_mcp = list(mcp_servers) if isinstance(mcp_servers, list) else fav_mcp
    return (
        filter_to_available(raw_skills, available_skills) if available_skills else raw_skills,
        filter_to_available(raw_mcp, available_mcp) if available_mcp else raw_mcp,
    )


def save_user_tool_defaults(
    user_id: str | None,
    *,
    skills: list[str] | None = None,
    mcp_servers: list[str] | None = None,
) -> dict[str, object]:
    updates: dict[str, object] = {}
    if skills is not None:
        updates["skills"] = skills
    if mcp_servers is not None:
        updates["mcp_servers"] = mcp_servers
    if not updates:
        return load_user_settings(user_id)
    return save_user_settings(user_id, **updates)


def get_user_task_feature_flags(user_id: str | None) -> dict[str, bool]:
    settings = load_user_settings(user_id)
    return {
        "guardrail_enabled": bool(settings.get("guardrail_enabled", False)),
        "memory_enabled": bool(settings.get("memory_enabled", False)),
        "llm_gateway_enabled": bool(settings.get("llm_gateway_enabled", False)),
    }


def get_user_preferred_model(user_id: str | None) -> str | None:
    settings = load_user_settings(user_id)
    raw = settings.get("model_name")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def save_user_task_feature_flags(
    user_id: str | None,
    *,
    guardrail_enabled: bool | None = None,
    memory_enabled: bool | None = None,
    llm_gateway_enabled: bool | None = None,
    model_name: str | None = None,
) -> dict[str, object]:
    updates: dict[str, object] = {}
    if guardrail_enabled is not None:
        updates["guardrail_enabled"] = guardrail_enabled
    if memory_enabled is not None:
        updates["memory_enabled"] = memory_enabled
    if llm_gateway_enabled is not None:
        updates["llm_gateway_enabled"] = llm_gateway_enabled
    if model_name is not None and str(model_name).strip():
        updates["model_name"] = str(model_name).strip()
    if not updates:
        return load_user_settings(user_id)
    return save_user_settings(user_id, **updates)


def is_knowledge_graph_enabled(user_id: str | None) -> bool:
    return bool(load_user_settings(user_id).get("knowledge_graph_enabled", False))


def get_graph_pattern(user_id: str | None) -> str:
    raw = load_user_settings(user_id).get("graph_pattern")
    return str(raw).strip() if isinstance(raw, str) and raw.strip() else "pattern1"
