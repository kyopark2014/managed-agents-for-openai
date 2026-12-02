"""Map Skill/MCP selections onto Bedrock Managed Agents for OpenAI (BMA).

BMA constraints (preview):
- Skills: filesystem under environment.capability_directories (`SKILL.md`)
  Until sandbox discovery is enough, selected skills are also injected into the
  user prompt from local `application/skills/*/SKILL.md`.
- MCP: STDIO servers configured on the session (`agent.tools`), running inside
  the execution environment (self-hosted or AgentCore Runtime image).
- Subagents / code-mode are not supported in preview.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from application import utils

logger = logging.getLogger("managed_capabilities")

_APPLICATION_DIR = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.join(_APPLICATION_DIR, "skills")

# UI MCP name → optional STDIO server label in config `bma_mcp_servers`
# Keep websearch as a placeholder; wire a STDIO/Gateway server in config when ready.
GATEWAY_MCP_MAP: dict[str, dict[str, str]] = {
    "websearch": {
        "label": "websearch",
        "default_name": "websearch",
    },
}


def list_local_skill_names() -> list[str]:
    if not os.path.isdir(SKILLS_DIR):
        return []
    names: list[str] = []
    for entry in sorted(os.listdir(SKILLS_DIR)):
        skill_md = os.path.join(SKILLS_DIR, entry, "SKILL.md")
        if os.path.isfile(skill_md):
            names.append(entry)
    return names


def read_skill_markdown(skill_name: str) -> str | None:
    path = os.path.join(SKILLS_DIR, skill_name, "SKILL.md")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError as exc:
        logger.warning("Failed to read skill %s: %s", skill_name, exc)
        return None


def build_skill_prompt_block(skill_names: list[str] | None) -> str:
    """Inject selected SKILL.md contents into the turn prompt."""
    names = [n.strip() for n in (skill_names or []) if n and str(n).strip()]
    if not names:
        return ""
    parts: list[str] = [
        "## Attached skills",
        "These are optional capabilities for this task. "
        "Do **not** summarize, list, or introduce them unless the user asks about "
        "skills or the request clearly needs one. "
        "For greetings or unrelated small talk, reply normally and ignore this block. "
        "Paths under `skills/<name>/` may also exist in the workspace capability directory.",
    ]
    for name in names:
        body = read_skill_markdown(name)
        if not body:
            parts.append(f"\n### skill:{name}\n(skill file missing)\n")
            continue
        parts.append(f"\n### skill:{name}\n{body}\n")
    return "\n".join(parts)


def compose_prompt_with_skills(prompt: str, skill_names: list[str] | None) -> str:
    block = build_skill_prompt_block(skill_names)
    if not block:
        return prompt
    return f"{prompt.rstrip()}\n\n---\n{block}"


def resolve_stdio_mcp_servers(
    selected: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Filter config `bma_mcp_servers` by UI selection labels."""
    cfg = utils.load_config()
    raw = cfg.get("bma_mcp_servers")
    if not isinstance(raw, list):
        return []
    wanted = {
        n.strip()
        for n in (selected or [])
        if n and str(n).strip()
    }
    if not wanted:
        return [s for s in raw if isinstance(s, dict)]
    out: list[dict[str, Any]] = []
    for server in raw:
        if not isinstance(server, dict):
            continue
        label = (
            server.get("server_label")
            or server.get("name")
            or ""
        ).strip()
        if label in wanted:
            out.append(server)
    return out


def import_gateway_settings_from_agent_skills() -> dict[str, Any]:
    """Optional: copy account/region/S3 hints from sibling agent-skills config."""
    sibling = os.path.abspath(
        os.path.join(
            _APPLICATION_DIR, "..", "..", "agent-skills", "application", "config.json"
        )
    )
    updates: dict[str, Any] = {}
    try:
        import json

        with open(sibling, encoding="utf-8") as f:
            src = json.load(f)
    except (OSError, json.JSONDecodeError):
        return updates

    for key in ("accountId", "region", "s3_bucket"):
        if key in src and src[key]:
            updates[key] = src[key]
    return updates
