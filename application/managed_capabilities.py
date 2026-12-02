"""Map Skill/MCP selections onto Bedrock Managed Agents for OpenAI (BMA).

BMA constraints (preview):
- Skills: filesystem under environment.capability_directories (`SKILL.md`)
  Selected skills are also injected into the user prompt from local packages.
- MCP:
  - AgentCore Gateway via `{type: mcp, connector_id: gateway_arn}`
    (``managed-agent`` / websearch / use-vault share one Gateway)
  - STDIO servers via `{server_label, transport: {type: stdio, ...}}`
    (wired to sibling ``agent-skills/application`` scripts when present)
- Subagents / code-mode are not supported in preview.
"""

from __future__ import annotations

import logging
import os
import shutil
from typing import Any

from application import utils

logger = logging.getLogger("managed_capabilities")

_APPLICATION_DIR = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.join(_APPLICATION_DIR, "skills")
AGENT_SKILLS_APP = os.path.abspath(
    os.path.join(_APPLICATION_DIR, "..", "..", "agent-skills", "application")
)

DEFAULT_VAULT_ACTOR_ID = "kyopark2014@gmail.com"

# UI names that attach the shared AgentCore Gateway ``managed-agent``.
GATEWAY_UI_NAMES = frozenset({"managed-agent", "websearch", "use-vault"})

_MANAGED_AGENT_GATEWAY_KEYS = {
    "arn_key": "agentcore_managed_agent_gateway_arn",
    "id_key": "agentcore_managed_agent_gateway_id",
    "url_key": "agentcore_managed_agent_gateway_url",
    "name_key": "agentcore_managed_agent_gateway_name",
    "default_name": "managed-agent",
}

GATEWAY_MCP_MAP: dict[str, dict[str, str]] = {
    "managed-agent": {**_MANAGED_AGENT_GATEWAY_KEYS},
    "websearch": {**_MANAGED_AGENT_GATEWAY_KEYS},
    "use-vault": {**_MANAGED_AGENT_GATEWAY_KEYS},
}

SKILL_TO_GATEWAY_MCP: dict[str, str] = {
    "my-vaults": "use-vault",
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


def _load_agent_skills_config() -> dict[str, Any]:
    import json

    path = os.path.join(AGENT_SKILLS_APP, "config.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _python_bin() -> str:
    return shutil.which("python3") or shutil.which("python") or "python3"


def _npx_bin() -> str:
    return shutil.which("npx") or "npx"


def _agent_skills_script(filename: str) -> str | None:
    path = os.path.join(AGENT_SKILLS_APP, filename)
    return path if os.path.isfile(path) else None


# Self-hosted BMA rejects inline transport.env; inherit via env_vars + exec-server.
_MCP_INHERITED_ENV: dict[str, str] = {}


def reset_mcp_inherited_env() -> None:
    global _MCP_INHERITED_ENV
    _MCP_INHERITED_ENV = {}


def take_mcp_inherited_env() -> dict[str, str]:
    """Return and clear env values that STDIO MCP tools requested via env_vars."""
    global _MCP_INHERITED_ENV
    out = dict(_MCP_INHERITED_ENV)
    _MCP_INHERITED_ENV = {}
    return out


def _stdio_tool(
    label: str,
    *,
    command: str,
    args: list[str],
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    allowed_tools: list[str] | None = None,
) -> dict[str, Any]:
    """Build an OpenAI/BMA Agents API MCP tool (stdio).

    Required shape: ``{type: mcp, server_label, transport: {type: stdio, command, cwd}}``.
    Self-hosted sessions must not send secret values in ``transport.env`` — put names
    in ``env_vars`` and inject values into the exec-server process instead.
    """
    transport: dict[str, Any] = {
        "type": "stdio",
        "command": command,
        "args": args,
        "cwd": cwd or AGENT_SKILLS_APP,
    }
    if env:
        for key, value in env.items():
            if key and value is not None:
                _MCP_INHERITED_ENV[str(key)] = str(value)
        transport["env_vars"] = sorted({str(k) for k in env if k})
    tool: dict[str, Any] = {
        "type": "mcp",
        "server_label": label,
        "transport": transport,
    }
    if allowed_tools:
        tool["allowed_tools"] = list(allowed_tools)
    return tool


def build_stdio_mcp_from_agent_skills(ui_name: str) -> dict[str, Any] | None:
    """Build a BMA STDIO MCP tool definition from sibling agent-skills scripts."""
    name = (ui_name or "").strip()
    if not name or name in GATEWAY_UI_NAMES:
        return None

    py = _python_bin()
    npx = _npx_bin()
    app = AGENT_SKILLS_APP

    script_map = {
        "use-aws": "mcp_server_use_aws.py",
        "tavily": "mcp_server_tavily.py",
        "knowledge base": "mcp_server_retrieve.py",
        "trade info": "mcp_server_trade_info.py",
        "image generation": "mcp_server_image_generation.py",
        "text_extraction": "mcp_server_text_extraction.py",
        "memory": "mcp_server_memory.py",
        "graph memory": "mcp_server_graph_memory.py",
        "gog": "mcp_server_gog.py",
        "browser-use": "mcp_server_brower_use.py",
        "pubmed": "mcp_server_pubmed.py",
        "chembl": "mcp_server_chembl.py",
        "clinicaltrial": "mcp_server_clinicaltrial.py",
        "arxiv-manual": "mcp_server_arxiv.py",
        "weather": "mcp_server_weather.py",
    }
    if name in script_map:
        script = _agent_skills_script(script_map[name])
        if not script:
            logger.info("Skip MCP %s: missing %s", name, script_map[name])
            return None
        env = {"PYTHONPATH": app} if name in {
            "knowledge base",
            "image generation",
            "memory",
            "graph memory",
            "browser-use",
        } else {}
        return _stdio_tool(name, command=py, args=[script], env=env)

    if name == "aws documentation":
        cmd = shutil.which("awslabs.aws-documentation-mcp-server")
        if cmd:
            return _stdio_tool(
                name,
                command=cmd,
                args=[],
                env={"FASTMCP_LOG_LEVEL": "ERROR"},
            )
        uvx = shutil.which("uvx")
        if not uvx:
            logger.info("Skip MCP %s: awslabs server / uvx not found", name)
            return None
        return _stdio_tool(
            name,
            command=uvx,
            args=["awslabs.aws-documentation-mcp-server"],
            env={"FASTMCP_LOG_LEVEL": "ERROR"},
        )

    if name == "web_fetch":
        return _stdio_tool(
            name,
            command=npx,
            args=["-y", "mcp-server-fetch-typescript"],
        )

    if name == "filesystem":
        parent = os.path.dirname(app)
        contents = os.path.join(parent, "contents")
        return _stdio_tool(
            name,
            command=npx,
            args=[
                "-y",
                "@modelcontextprotocol/server-filesystem",
                parent,
                app,
                contents,
            ],
        )

    if name == "slack":
        sibling = _load_agent_skills_config()
        token = (
            os.environ.get("SLACK_BOT_TOKEN", "")
            or str(sibling.get("slack_bot_token") or "")
        )
        team = (
            os.environ.get("SLACK_TEAM_ID", "")
            or str(sibling.get("slack_team_id") or "")
        )
        if not token:
            logger.info("Skip MCP slack: SLACK_BOT_TOKEN missing")
            return None
        return _stdio_tool(
            name,
            command=npx,
            args=["-y", "@modelcontextprotocol/server-slack"],
            env={"SLACK_BOT_TOKEN": token, "SLACK_TEAM_ID": team},
        )

    if name == "notion":
        sibling = _load_agent_skills_config()
        token = (
            os.environ.get("NOTION_TOKEN", "")
            or str(sibling.get("notion_api_key") or "")
        )
        if not token:
            logger.info("Skip MCP notion: notion_api_key missing")
            return None
        return _stdio_tool(
            name,
            command=npx,
            args=["-y", "@notionhq/notion-mcp-server"],
            env={"NOTION_TOKEN": token},
        )

    if name == "obsidian":
        memo = os.path.expanduser("~/Documents/memo")
        return _stdio_tool(
            name,
            command=npx,
            args=["-y", "obsidian-mcp", memo],
        )

    if name == "outlook":
        script = os.path.join(app, "outlook-mac", "outlook_mcp.py")
        if not os.path.isfile(script):
            logger.info("Skip MCP outlook: outlook_mcp.py missing")
            return None
        return _stdio_tool(
            name,
            command=script if os.access(script, os.X_OK) else py,
            args=[] if os.access(script, os.X_OK) else [script],
            env={"OUTLOOK_MCP_LOG_LEVEL": "INFO"},
        )

    # notion-remote / excalidraw / others need extra OAuth wiring — skip quietly.
    logger.info("Skip MCP %s: no BMA STDIO mapping yet", name)
    return None


def _gateway_arn_from_config(cfg: dict[str, Any]) -> str | None:
    for key in (
        "agentcore_managed_agent_gateway_arn",
        "agentcore_use_vault_gateway_arn",
        "agentcore_websearch_gateway_arn",
    ):
        arn = (cfg.get(key) or "").strip()
        if arn:
            return arn
    for id_key in (
        "agentcore_managed_agent_gateway_id",
        "agentcore_use_vault_gateway_id",
        "agentcore_websearch_gateway_id",
    ):
        gateway_id = (cfg.get(id_key) or "").strip()
        if not gateway_id:
            continue
        gw_region = (
            cfg.get("agentcore_managed_agent_gateway_region")
            or cfg.get("agentcore_websearch_gateway_region")
            or "us-west-2"
        )
        account = str(cfg.get("accountId") or "").strip()
        if gateway_id and account:
            return (
                f"arn:aws:bedrock-agentcore:{gw_region}:{account}:gateway/{gateway_id}"
            )
    return None


def resolve_gateway_mcp_tool(
    selected: list[str] | None = None,
) -> dict[str, Any] | None:
    """One BMA ``type: mcp`` tool for the shared managed-agent Gateway."""
    wanted = {
        n.strip()
        for n in (selected or [])
        if n and str(n).strip()
    }
    if not (wanted & GATEWAY_UI_NAMES):
        return None
    cfg = utils.load_config()
    arn = _gateway_arn_from_config(cfg)
    if not arn:
        logger.info(
            "Skip managed-agent Gateway MCP: ARN missing "
            "(import from agent-skills / claude-managed-agent config)"
        )
        return None
    return {
        "type": "mcp",
        "server_label": "managed-agent",
        "connector_id": arn,
    }


def resolve_stdio_mcp_servers(
    selected: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Filter config `bma_mcp_servers` by UI selection labels."""
    cfg = utils.load_config()
    raw = cfg.get("bma_mcp_servers")
    if not isinstance(raw, list):
        raw = []
    wanted = {
        n.strip()
        for n in (selected or [])
        if n and str(n).strip() and n.strip() not in GATEWAY_UI_NAMES
    }
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(raw, list):
        for server in raw:
            if not isinstance(server, dict):
                continue
            label = (
                server.get("server_label")
                or server.get("name")
                or ""
            ).strip()
            if not label or label in GATEWAY_UI_NAMES:
                continue
            if selected is not None and label not in wanted:
                continue
            out.append(server)
            seen.add(label)

    # Fall back to agent-skills script mappings for selected names not in config.
    for name in sorted(wanted):
        if name in seen:
            continue
        tool = build_stdio_mcp_from_agent_skills(name)
        if tool:
            out.append(tool)
            seen.add(name)
    return out


def resolve_bma_mcp_tools(selected: list[str] | None = None) -> list[dict[str, Any]]:
    """Session ``agent.tools`` entries: Gateway connector + STDIO servers."""
    tools: list[dict[str, Any]] = []
    gateway = resolve_gateway_mcp_tool(selected)
    if gateway:
        tools.append(gateway)
    tools.extend(resolve_stdio_mcp_servers(selected))
    return tools


def augment_mcp_for_skills(
    skill_names: list[str] | None,
    mcp_servers: list[str] | None,
) -> list[str]:
    """Auto-attach Gateway MCPs required by selected skills (e.g. my-vaults)."""
    out: list[str] = []
    seen: set[str] = set()
    for name in mcp_servers or []:
        value = (name or "").strip()
        if value and value not in seen:
            out.append(value)
            seen.add(value)
    for skill in skill_names or []:
        mapped = SKILL_TO_GATEWAY_MCP.get((skill or "").strip())
        if mapped and mapped not in seen:
            out.append(mapped)
            seen.add(mapped)
    return out


def import_gateway_settings_from_agent_skills() -> dict[str, Any]:
    """Copy AgentCore managed-agent gateway / use-vault fields from siblings."""
    import json

    updates: dict[str, Any] = {}
    candidates = [
        os.path.abspath(
            os.path.join(
                _APPLICATION_DIR, "..", "..", "claude-managed-agent", "application", "config.json"
            )
        ),
        os.path.abspath(
            os.path.join(
                _APPLICATION_DIR, "..", "..", "agent-skills", "application", "config.json"
            )
        ),
        os.path.abspath(
            os.path.join(
                _APPLICATION_DIR, "..", "..", "ob-note", "MCP", "use-vault", "config.json"
            )
        ),
    ]
    keys = [
        "agentcore_managed_agent_gateway_name",
        "agentcore_managed_agent_gateway_region",
        "agentcore_managed_agent_gateway_id",
        "agentcore_managed_agent_gateway_url",
        "agentcore_managed_agent_gateway_arn",
        "agentcore_managed_agent_gateway_role",
        "agentcore_websearch_gateway_name",
        "agentcore_websearch_gateway_region",
        "agentcore_websearch_gateway_id",
        "agentcore_websearch_gateway_url",
        "agentcore_websearch_gateway_arn",
        "agentcore_websearch_gateway_role",
        "agentcore_use_vault_gateway_name",
        "agentcore_use_vault_gateway_region",
        "agentcore_use_vault_gateway_id",
        "agentcore_use_vault_gateway_url",
        "agentcore_use_vault_gateway_arn",
        "agentcore_use_vault_gateway_role",
        "use_vault_mcp_runtime_arn",
        "use_vault_mcp_url",
        "use_vault_mcp_region",
        "use_vault_actor_id",
        "s3_bucket",
        "accountId",
    ]
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as f:
                src = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(src, dict):
            continue
        for key in keys:
            if key in updates and updates[key]:
                continue
            if key == "use_vault_mcp_runtime_arn":
                value = src.get(key) or src.get("agent_runtime_arn")
            elif key == "use_vault_mcp_url":
                value = src.get(key) or src.get("mcp_url")
            elif key == "use_vault_actor_id":
                value = src.get(key) or DEFAULT_VAULT_ACTOR_ID
            else:
                value = src.get(key)
            if value:
                updates[key] = value

    gateway_id = (
        updates.get("agentcore_managed_agent_gateway_id")
        or updates.get("agentcore_websearch_gateway_id")
        or ""
    ).strip()
    account = str(updates.get("accountId") or "").strip()
    gw_region = (
        updates.get("agentcore_managed_agent_gateway_region")
        or updates.get("agentcore_websearch_gateway_region")
        or "us-west-2"
    )
    if gateway_id and account:
        arn = f"arn:aws:bedrock-agentcore:{gw_region}:{account}:gateway/{gateway_id}"
        updates.setdefault("agentcore_managed_agent_gateway_arn", arn)
        updates.setdefault("agentcore_websearch_gateway_arn", arn)
        updates.setdefault("agentcore_use_vault_gateway_arn", arn)
        updates.setdefault("agentcore_managed_agent_gateway_name", "managed-agent")
        updates.setdefault("agentcore_managed_agent_gateway_id", gateway_id)
        updates.setdefault("agentcore_managed_agent_gateway_region", gw_region)
    if "use_vault_actor_id" not in updates:
        updates["use_vault_actor_id"] = DEFAULT_VAULT_ACTOR_ID
    return updates
