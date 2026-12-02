"""Bedrock Managed Agents for OpenAI (BMA) client.

UI runs locally; agent loop / sessions run on Bedrock Mantle.
Tool execution uses a customer-provided environment (self-hosted via
`codex exec-server`, or AgentCore Runtime).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from typing import Any, Iterator
from urllib.parse import urlencode

import boto3
import requests
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

from application import managed_capabilities
from application import utils

logger = logging.getLogger("bma_agent")

MODEL_MAP: dict[str, str] = {
    "GPT 6.1 Sol": "openai.gpt-6.1-sol",
    "GPT 5.6 Luna": "openai.gpt-5.6-luna",
    "GPT 5.6": "openai.gpt-5.6-luna",
}

DEFAULT_MODEL_NAME = "GPT 6.1 Sol"
DEFAULT_SYSTEM = (
    "You are a helpful autonomous coding assistant running on "
    "Amazon Bedrock Managed Agents for OpenAI. Prefer clear, concise answers. "
    "Use workspace tools when they help."
)

_ensure_lock = threading.Lock()
_session_lock = threading.Lock()
SIGNING_SERVICE = "bedrock-mantle"


class BoundSession:
    """In-process BMA session bound to a UI task (runtime_session_id)."""

    __slots__ = ("session_id", "environment_id", "exec_proc", "model_id")

    def __init__(
        self,
        *,
        session_id: str,
        environment_id: str,
        exec_proc: ExecServerProcess | None,
        model_id: str,
    ):
        self.session_id = session_id
        self.environment_id = environment_id
        self.exec_proc = exec_proc
        self.model_id = model_id


# runtime_session_id (task id) → live BMA session
_bound_sessions: dict[str, BoundSession] = {}


def resolve_model_id(model_name: str | None) -> str:
    if not model_name:
        return MODEL_MAP[DEFAULT_MODEL_NAME]
    if model_name.startswith("openai."):
        return model_name
    return MODEL_MAP.get(model_name, MODEL_MAP[DEFAULT_MODEL_NAME])


def mantle_endpoint(region: str) -> str:
    return f"https://bedrock-mantle.{region}.api.aws"


def load_managed_config() -> dict[str, Any]:
    cfg = utils.load_config()
    region = cfg.get("region") or "us-east-1"
    account_id = str(cfg.get("accountId") or "").strip()
    role_arn = (cfg.get("bma_role_arn") or cfg.get("claude_managed_role_arn") or "").strip()
    api_role_arn = (
        cfg.get("bma_api_role_arn")
        or cfg.get("claude_managed_api_role_arn")
        or role_arn
    ).strip()
    workspace = (cfg.get("bma_workspace_directory") or "").strip()
    if not workspace:
        workspace = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "workspace"
        )
    skills_dir = os.path.join(workspace, "skills")
    return {
        "region": region,
        "account_id": account_id,
        "endpoint": (cfg.get("bma_endpoint") or mantle_endpoint(region)).rstrip("/"),
        "role_arn": role_arn,
        "api_role_arn": api_role_arn,
        "system": (cfg.get("bma_system") or DEFAULT_SYSTEM).strip(),
        "environment_type": (cfg.get("bma_environment_type") or "self_hosted").strip(),
        "workspace_directory": workspace,
        "capability_directories": cfg.get("bma_capability_directories")
        or [skills_dir],
        "codex_path": (cfg.get("bma_codex_path") or "").strip(),
        "runtime_arn": (cfg.get("bma_runtime_arn") or "").strip(),
        "runtime_qualifier": (cfg.get("bma_runtime_qualifier") or "DEFAULT").strip(),
        "aws_profile": (cfg.get("bma_aws_profile") or os.environ.get("AWS_PROFILE") or "").strip(),
    }


def assume_role_credentials(
    role_arn: str,
    region: str,
    *,
    attempts: int = 8,
    delay_seconds: float = 3.0,
) -> dict[str, str]:
    from botocore.exceptions import ClientError

    sts = boto3.client("sts", region_name=region)
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            out = sts.assume_role(
                RoleArn=role_arn,
                RoleSessionName="managed-agents-for-openai",
                DurationSeconds=3600,
            )
            creds = out["Credentials"]
            return {
                "access_key": creds["AccessKeyId"],
                "secret_key": creds["SecretAccessKey"],
                "token": creds["SessionToken"],
            }
        except ClientError as exc:
            last_error = exc
            code = exc.response.get("Error", {}).get("Code", "")
            if code not in {"AccessDenied", "AccessDeniedException"} or attempt + 1 >= attempts:
                raise
            logger.info(
                "AssumeRole not ready yet (%s/%s); waiting %.0fs…",
                attempt + 1,
                attempts,
                delay_seconds,
            )
            time.sleep(delay_seconds)
    assert last_error is not None
    raise last_error


def _resolve_botocore_credentials(
    region: str,
    role_arn: str | None,
) -> Credentials:
    if role_arn:
        raw = assume_role_credentials(role_arn, region)
        return Credentials(
            access_key=raw["access_key"],
            secret_key=raw["secret_key"],
            token=raw["token"],
        )
    session = boto3.Session(region_name=region)
    frozen = session.get_credentials()
    if frozen is None:
        raise RuntimeError("No AWS credentials available for BMA API signing")
    return frozen.get_frozen_credentials()


class BmaClient:
    """Minimal SigV4 REST client for bedrock-mantle OpenAI Agents API."""

    def __init__(
        self,
        *,
        region: str,
        endpoint: str,
        role_arn: str | None = None,
        timeout: float | tuple[float, float] = (30.0, 120.0),
    ):
        self.region = region
        self.endpoint = endpoint.rstrip("/")
        self.role_arn = role_arn
        # (connect, read) — long agent turns should poll, not block forever on POST.
        self.timeout = timeout
        self._creds = _resolve_botocore_credentials(region, role_arn)

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        stream: bool = False,
        headers: dict[str, str] | None = None,
        timeout: float | tuple[float, float] | None = None,
    ) -> requests.Response:
        url = f"{self.endpoint}{path}"
        data = None
        req_headers = {"Accept": "application/json"}
        if headers:
            req_headers.update(headers)
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            req_headers["Content-Type"] = "application/json"

        aws_req = AWSRequest(method=method.upper(), url=url, data=data, headers=req_headers)
        SigV4Auth(self._creds, SIGNING_SERVICE, self.region).add_auth(aws_req)
        prepared = dict(aws_req.headers.items())

        # Stream: no read timeout. Non-stream: default or override.
        req_timeout: float | tuple[float, float] | None
        if stream:
            req_timeout = (30.0, None)  # type: ignore[assignment]
        elif timeout is not None:
            req_timeout = timeout
        else:
            req_timeout = self.timeout

        response = requests.request(
            method=method.upper(),
            url=url,
            data=data,
            headers=prepared,
            timeout=req_timeout,
            stream=stream,
        )
        return response

    def request_json(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: float | tuple[float, float] | None = None,
    ) -> Any:
        response = self._signed_request(
            method, path, body=body, stream=False, timeout=timeout
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"BMA {method} {path} failed ({response.status_code}): {response.text[:2000]}"
            )
        if not response.content:
            return {}
        return response.json()

    def create_session(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.request_json("POST", "/openai/v1/agents/sessions", body=body)

    def delete_session(self, session_id: str) -> Any:
        return self.request_json("DELETE", f"/openai/v1/agents/sessions/{session_id}")

    def get_session(self, session_id: str) -> dict[str, Any]:
        return self.request_json(
            "GET",
            f"/openai/v1/agents/sessions/{session_id}",
            timeout=(15.0, 30.0),
        )

    def submit_events(self, session_id: str, events: list[dict[str, Any]]) -> Any:
        # Docs: empty body ack is enough; completion comes via items/events.
        # Keep a moderate read timeout so a hung POST fails fast and we fall back
        # to polling (do not open unread SSE before this — it can deadlock).
        return self.request_json(
            "POST",
            f"/openai/v1/agents/sessions/{session_id}/events",
            body={"events": events},
            timeout=(30.0, 60.0),
        )

    def list_items(
        self,
        session_id: str,
        *,
        limit: int = 100,
        order: str = "asc",
        after: str | None = None,
    ) -> dict[str, Any]:
        query = {"limit": limit, "order": order}
        if after:
            query["after"] = after
        path = f"/openai/v1/agents/sessions/{session_id}/items?{urlencode(query)}"
        return self.request_json("GET", path)

    def stream_events(self, session_id: str) -> Iterator[dict[str, Any]]:
        path = f"/openai/v1/agents/sessions/{session_id}/events"
        response = self._signed_request(
            "GET",
            path,
            stream=True,
            headers={"Accept": "text/event-stream"},
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"BMA SSE failed ({response.status_code}): {response.text[:2000]}"
            )
        event_name = "message"
        data_lines: list[str] = []
        for raw in response.iter_lines(decode_unicode=True):
            if raw is None:
                continue
            line = raw if isinstance(raw, str) else raw.decode("utf-8", errors="replace")
            if line.startswith(":"):
                continue
            if not line.strip():
                if data_lines:
                    payload = "\n".join(data_lines)
                    data_lines = []
                    try:
                        parsed = json.loads(payload)
                    except json.JSONDecodeError:
                        parsed = {"type": event_name, "raw": payload}
                    if isinstance(parsed, dict) and "type" not in parsed:
                        parsed["type"] = event_name
                    yield parsed if isinstance(parsed, dict) else {"type": event_name, "data": parsed}
                    event_name = "message"
                continue
            if line.startswith("event:"):
                event_name = line[6:].strip() or "message"
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())


def get_client(region: str | None = None, *, role_arn: str | None = None) -> BmaClient:
    cfg = load_managed_config()
    aws_region = region or cfg["region"]
    assumed = role_arn if role_arn is not None else (cfg.get("api_role_arn") or None)
    return BmaClient(
        region=aws_region,
        endpoint=cfg["endpoint"],
        role_arn=assumed or None,
    )


def _environment_payload(cfg: dict[str, Any]) -> dict[str, Any]:
    env_type = cfg.get("environment_type") or "self_hosted"
    workspace = cfg["workspace_directory"]
    caps = list(cfg.get("capability_directories") or [])
    if env_type == "aws_bedrock_agentcore":
        runtime_arn = cfg.get("runtime_arn") or ""
        if not runtime_arn:
            raise RuntimeError(
                "bma_runtime_arn missing for aws_bedrock_agentcore environment. "
                "Set it in application/config.json or use self_hosted."
            )
        return {
            "type": "aws_bedrock_agentcore",
            "runtime_arn": runtime_arn,
            "runtime_qualifier": cfg.get("runtime_qualifier") or "DEFAULT",
            "workspace_directory": workspace,
            "capability_directories": caps,
        }
    return {
        "type": "self_hosted",
        "workspace_directory": workspace,
        "capability_directories": caps,
    }


def _build_mcp_tools(mcp_names: list[str] | None) -> list[dict[str, Any]]:
    """Build BMA agent.tools: managed-agent Gateway connector + STDIO servers.

    Prefer ``managed_capabilities.resolve_bma_mcp_tools`` (agent-skills list +
    shared Gateway ARN). Fall back to legacy single-server env-style keys.
    """
    from application import managed_capabilities

    managed_capabilities.reset_mcp_inherited_env()
    tools = managed_capabilities.resolve_bma_mcp_tools(mcp_names)
    if tools:
        return tools

    cfg = utils.load_config()
    label = (cfg.get("bma_mcp_label") or "").strip()
    command = (cfg.get("bma_mcp_command") or "").strip()
    if not label or not command:
        return []
    if mcp_names is not None and label not in mcp_names and "stdio" not in mcp_names:
        return []
    args = cfg.get("bma_mcp_args") or []
    allowed = cfg.get("bma_mcp_allowed_tools") or []
    tool = managed_capabilities._stdio_tool(
        label,
        command=command,
        args=args if isinstance(args, list) else [],
        cwd=cfg.get("bma_mcp_cwd") or cfg.get("bma_workspace_directory") or "",
        allowed_tools=allowed if isinstance(allowed, list) else None,
    )
    return [tool]


def build_session_body(
    cfg: dict[str, Any],
    *,
    model_name: str | None = None,
    mcp_names: list[str] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "agent": {
            "model": resolve_model_id(model_name),
            "instructions": cfg.get("system") or DEFAULT_SYSTEM,
        },
        "environment": _environment_payload(cfg),
        "stream": False,
    }
    if cfg.get("role_arn"):
        body["role_arn"] = cfg["role_arn"]
    tools = _build_mcp_tools(mcp_names)
    if tools:
        body["agent"]["tools"] = tools
    return body


def ensure_workspace(cfg: dict[str, Any]) -> None:
    workspace = cfg["workspace_directory"]
    skills = os.path.join(workspace, "skills")
    os.makedirs(skills, exist_ok=True)
    # Mirror selected local skill packages into workspace for capability discovery.
    src_skills = managed_capabilities.SKILLS_DIR
    if os.path.isdir(src_skills):
        import shutil

        for name in os.listdir(src_skills):
            src = os.path.join(src_skills, name)
            dst = os.path.join(skills, name)
            if not os.path.isdir(src):
                continue
            if not os.path.isfile(os.path.join(src, "SKILL.md")):
                continue
            if os.path.isdir(dst):
                continue
            shutil.copytree(src, dst)


def ensure_managed_resources(*, model_name: str | None = None) -> dict[str, Any]:
    _ = model_name
    with _ensure_lock:
        cfg = load_managed_config()
        if not cfg["role_arn"] or not cfg["api_role_arn"]:
            raise RuntimeError(
                "bma_role_arn missing. Run: python installer.py"
            )
        ensure_workspace(cfg)
        full = utils.load_config()
        if not full.get("accountId"):
            account_id = str(
                boto3.client("sts", region_name=cfg["region"])
                .get_caller_identity()["Account"]
            )
            full["accountId"] = account_id
            utils.save_config(full)
            cfg["account_id"] = account_id
        return cfg


class ExecServerProcess:
    """Manage `codex exec-server` attached to a BMA environment."""

    def __init__(self, proc: subprocess.Popen[str]):
        self.proc = proc

    def stop(self) -> None:
        if self.proc.poll() is not None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def _codex_version_tuple(codex: str) -> tuple[int, ...]:
    try:
        out = subprocess.check_output(
            [codex, "--version"],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=10,
        )
    except Exception:
        return (0, 0, 0)
    # e.g. "codex-cli 0.154.0"
    import re

    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    if not m:
        return (0, 0, 0)
    return tuple(int(x) for x in m.groups())


def _exec_server_remote_base(endpoint: str) -> str:
    """Codex appends `/cloud/environment/{id}/direct/register` to --remote.

    BMA serves that route under `/openai/v1/...`, so the remote base must include
    the `/openai/v1` prefix (plain mantle host returns 404).
    """
    base = (endpoint or "").rstrip("/")
    if base.endswith("/openai/v1"):
        return base
    return f"{base}/openai/v1"


def start_exec_server(
    cfg: dict[str, Any],
    *,
    environment_id: str,
    extra_env: dict[str, str] | None = None,
) -> ExecServerProcess | None:
    if (cfg.get("environment_type") or "self_hosted") != "self_hosted":
        return None
    codex = (cfg.get("codex_path") or "").strip()
    if not codex:
        # Try PATH
        from shutil import which

        codex = which("codex") or ""
    if not codex or not os.path.isfile(codex):
        logger.warning(
            "codex binary not found (set bma_codex_path). "
            "Self-hosted tool execution will not work until exec-server is attached."
        )
        return None

    remote = _exec_server_remote_base(cfg["endpoint"])
    version = _codex_version_tuple(codex)
    cmd = [
        codex,
        "exec-server",
        "--remote",
        remote,
        "--environment-id",
        environment_id,
    ]
    # BMA docs require Codex ≥ 0.154.0 for direct transport + AWS SigV4.
    child_env = os.environ.copy()
    # STDIO MCP secrets: declared as transport.env_vars, values live here.
    for key, value in (extra_env or {}).items():
        if key and value is not None:
            child_env[str(key)] = str(value)
    if version >= (0, 154, 0):
        cmd.extend(
            [
                "--remote-transport",
                "direct",
                "--aws-sigv4",
                "--aws-region",
                cfg["region"],
                "--aws-service",
                SIGNING_SERVICE,
            ]
        )
        # Prefer assumed session/API role creds so RegisterEnvironment works even
        # when the ambient IAM user lacks those actions.
        role_arn = (cfg.get("api_role_arn") or cfg.get("role_arn") or "").strip()
        if role_arn:
            try:
                raw = assume_role_credentials(role_arn, cfg["region"])
                child_env["AWS_ACCESS_KEY_ID"] = raw["access_key"]
                child_env["AWS_SECRET_ACCESS_KEY"] = raw["secret_key"]
                child_env["AWS_SESSION_TOKEN"] = raw["token"]
                child_env["AWS_REGION"] = cfg["region"]
                child_env["AWS_DEFAULT_REGION"] = cfg["region"]
                child_env.pop("AWS_PROFILE", None)
                child_env.pop("AWS_DEFAULT_PROFILE", None)
            except Exception as exc:
                logger.warning(
                    "Could not assume role for exec-server (%s); using ambient creds",
                    exc,
                )
                profile = (cfg.get("aws_profile") or "").strip()
                if profile:
                    cmd.extend(["--aws-profile", profile])
        else:
            profile = (cfg.get("aws_profile") or "").strip()
            if profile:
                cmd.extend(["--aws-profile", profile])
    else:
        logger.warning(
            "Codex %s is older than 0.154.0; BMA needs direct+SigV4 flags. "
            "Upgrade Codex CLI, or tool execution may fail to register.",
            ".".join(str(x) for x in version) if version != (0, 0, 0) else "unknown",
        )

    logger.info("Starting exec-server: %s", " ".join(cmd))
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=child_env,
    )
    # Wait briefly for registration; keep process if still alive.
    deadline = time.time() + 10
    while time.time() < deadline:
        if proc.poll() is not None:
            out = ""
            if proc.stdout:
                out = proc.stdout.read() or ""
            logger.error("exec-server exited early: %s", out[:2000])
            return None
        time.sleep(0.5)
    return ExecServerProcess(proc)


def _list_all_items(
    client: BmaClient, session_id: str
) -> tuple[list[dict[str, Any]], str | None]:
    """Return (items in asc order, opaque end cursor / last_id).

    AWS docs: pagination ``after`` must be the previous page's ``last_id``
    (opaque). Using a raw item ``id`` from ``order=desc`` causes
    ``Invalid session item cursor``.
    """
    items: list[dict[str, Any]] = []
    after: str | None = None
    last_id: str | None = None
    while True:
        page = client.list_items(session_id, limit=100, order="asc", after=after)
        batch = page.get("data") or page.get("items") or []
        for item in batch:
            if isinstance(item, dict):
                items.append(item)
        envelope_last = page.get("last_id")
        if envelope_last:
            last_id = envelope_last
        if not page.get("has_more"):
            break
        after = envelope_last
        if not after:
            break
    return items, last_id


def _items_after(
    client: BmaClient, session_id: str, after_id: str | None
) -> list[dict[str, Any]]:
    """List items newer than the opaque ``after`` cursor (order=asc)."""
    if not after_id:
        items, _ = _list_all_items(client, session_id)
        return items
    items: list[dict[str, Any]] = []
    after: str | None = after_id
    try:
        while True:
            page = client.list_items(session_id, limit=100, order="asc", after=after)
            batch = page.get("data") or page.get("items") or []
            for item in batch:
                if isinstance(item, dict):
                    items.append(item)
            if not page.get("has_more"):
                break
            after = page.get("last_id")
            if not after:
                break
        return items
    except Exception as exc:
        # Bad/stale cursor → fall back to full list; caller filters with known ids.
        msg = str(exc)
        if "Invalid session item cursor" in msg or "validation_error" in msg:
            logger.warning(
                "items after=%s rejected (%s); falling back to full list",
                after_id,
                exc,
            )
            items, _ = _list_all_items(client, session_id)
            return items
        raise


def _items_not_in(
    items: list[dict[str, Any]], known_ids: set[str]
) -> list[dict[str, Any]]:
    if not known_ids:
        return items
    out: list[dict[str, Any]] = []
    for item in items:
        iid = item.get("id")
        if iid and iid in known_ids:
            continue
        out.append(item)
    return out


def _item_type(item: dict[str, Any]) -> str:
    return (item.get("type") or item.get("item_type") or "").lower()


def _jsonish(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def _emit_tool_items(
    items: list[dict[str, Any]],
    *,
    notification_queue,
    emitted: dict[str, str],
) -> None:
    """Surface command_execution / mcp_call / function_call items as UI tool cards.

    The main turn path polls durable items (SSE is not kept open), so tool
    activity must be derived here — otherwise the UI only shows session/info.
    """
    if notification_queue is None:
        return

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        itype = _item_type(item)
        item_id = str(item.get("id") or f"item-{idx}")
        status = str(item.get("status") or "").lower()

        if itype in {"command_execution", "command_exec", "local_shell_call"}:
            command = item.get("command") or item.get("cmd") or ""
            cwd = item.get("cwd") or item.get("working_directory") or ""
            tool_name = "command_execution"
            tool_input = {"command": command, "cwd": cwd}
            fingerprint = f"call:{_jsonish(tool_input)}"
            if emitted.get(item_id) != fingerprint:
                notification_queue.register_tool(item_id, tool_name)
                notification_queue.tool_update(
                    item_id,
                    f"Tool: {tool_name}, Input: {_jsonish(tool_input)}",
                )
                emitted[item_id] = fingerprint

            output = (
                item.get("aggregated_output")
                or item.get("output")
                or item.get("stdout")
                or ""
            )
            exit_code = item.get("exit_code")
            done = status in {"completed", "failed", "declined"} or exit_code is not None
            if done and output is not None:
                result_key = f"{item_id}:result"
                result_payload = {
                    "exit_code": exit_code,
                    "status": status or None,
                    "duration_ms": item.get("duration_ms"),
                    "output": output,
                }
                result_fp = f"result:{_jsonish(result_payload)}"
                if emitted.get(result_key) != result_fp:
                    notification_queue.tool_update(
                        result_key,
                        f"Tool Result: {_jsonish(result_payload)}",
                    )
                    emitted[result_key] = result_fp
            continue

        if itype in {
            "mcp_call",
            "mcp_tool_call",
            "function_call",
            "web_search_call",
            "tool_call",
        }:
            name = (
                item.get("name")
                or item.get("tool_name")
                or item.get("tool")
                or itype
            )
            server = (
                item.get("server_label")
                or item.get("server")
                or item.get("mcp_server")
                or ""
            )
            arguments = (
                item.get("arguments")
                or item.get("input")
                or item.get("params")
                or {}
            )
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    arguments = {"raw": arguments}
            tool_input = dict(arguments) if isinstance(arguments, dict) else {
                "arguments": arguments
            }
            if server:
                tool_input = {**tool_input, "mcp_server": server}
            fingerprint = f"call:{name}:{_jsonish(tool_input)}"
            if emitted.get(item_id) != fingerprint:
                notification_queue.register_tool(item_id, str(name))
                notification_queue.tool_update(
                    item_id,
                    f"Tool: {name}, Input: {_jsonish(tool_input)}",
                    mcp_server=str(server) if server else None,
                )
                emitted[item_id] = fingerprint

            result = (
                item.get("result")
                or item.get("output")
                or item.get("content")
                or ""
            )
            done = status in {"completed", "failed", "declined", "success", "error"}
            if done or result:
                result_key = f"{item_id}:result"
                result_fp = f"result:{_jsonish(result)}"
                if emitted.get(result_key) != result_fp:
                    notification_queue.tool_update(
                        result_key,
                        f"Tool Result: {_jsonish(result) if not isinstance(result, str) else result}",
                        mcp_server=str(server) if server else None,
                    )
                    emitted[result_key] = result_fp


def _wait_for_turn(
    client: BmaClient,
    session_id: str,
    *,
    after_item_id: str | None = None,
    known_item_ids: set[str] | None = None,
    notification_queue=None,
    poll_seconds: float = 2.0,
    max_wait_seconds: float = 900.0,
) -> str:
    """Poll session status + durable items until idle/failed (AWS example pattern).

    When ``after_item_id`` / ``known_item_ids`` are set, only assistant text from
    newer items is returned (needed when reusing one session across turns).
    Command/MCP items from the same window are forwarded as UI tool cards.
    """
    started = time.time()
    last_text = ""
    saw_progress = False
    known = known_item_ids or set()
    emitted_tools: dict[str, str] = {}

    def _new_items() -> list[dict[str, Any]]:
        items = _items_after(client, session_id, after_item_id)
        return _items_not_in(items, known)

    while time.time() - started < max_wait_seconds:
        if notification_queue is not None:
            notification_queue.ping()
        try:
            status = client.get_session(session_id)
        except Exception as exc:
            logger.warning("get_session poll failed: %s", exc)
            time.sleep(poll_seconds)
            continue

        state = (status.get("status") or status.get("state") or "").lower()
        if state in {"in_progress", "running"}:
            saw_progress = True
        if state == "failed":
            err = status.get("error") or status
            raise RuntimeError(f"Session failed: {err}")

        try:
            items = _new_items()
            _emit_tool_items(
                items,
                notification_queue=notification_queue,
                emitted=emitted_tools,
            )
            text = _assistant_text_from_items(items, latest_only=True)
            if text and text != last_text:
                last_text = text
                if notification_queue is not None:
                    notification_queue.stream(text)
        except Exception as exc:
            logger.warning("list_items poll failed: %s", exc)

        if state == "idle" and (saw_progress or last_text or time.time() - started > 5):
            if saw_progress or last_text:
                break
            if time.time() - started < 15:
                time.sleep(poll_seconds)
                continue
            break

        time.sleep(poll_seconds)

    if not last_text:
        try:
            items = _new_items()
            _emit_tool_items(
                items,
                notification_queue=notification_queue,
                emitted=emitted_tools,
            )
            last_text = _assistant_text_from_items(items, latest_only=True)
        except Exception:
            pass
    return last_text.strip()


def _extract_text_from_item(item: dict[str, Any]) -> str:
    parts: list[str] = []
    content = item.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype in ("output_text", "text", "input_text"):
                text = block.get("text") or ""
                if text:
                    parts.append(str(text))
            elif "text" in block and isinstance(block["text"], str):
                parts.append(block["text"])
    elif isinstance(content, str):
        parts.append(content)
    # Some item shapes nest message under `message`
    message = item.get("message")
    if isinstance(message, dict):
        parts.append(_extract_text_from_item(message))
    return "".join(parts)


def _assistant_text_from_items(
    items: list[dict[str, Any]],
    *,
    latest_only: bool = False,
) -> str:
    chunks: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        itype = (item.get("type") or item.get("item_type") or "").lower()
        role = (item.get("role") or "").lower()
        if "assistant" in itype or role == "assistant" or (
            "message" in itype and role != "user"
        ):
            text = _extract_text_from_item(item)
            if text.strip():
                chunks.append(text.strip())
        elif itype in ("reasoning", "reasoning_summary"):
            continue
    if latest_only and chunks:
        return chunks[-1]
    return "\n\n".join(chunks).strip()


def _handle_stream_event(
    event: dict[str, Any],
    *,
    notification_queue,
    tool_counter: list[int],
    accumulated: list[str],
) -> str | None:
    """Return 'break' to stop streaming, 'error' message to raise, else None."""
    etype = event.get("type") or ""

    if etype in (
        "response.output_text.delta",
        "agent.message.delta",
        "output_text.delta",
    ):
        delta = event.get("delta") or event.get("text") or ""
        if delta:
            accumulated[0] += str(delta)
            if notification_queue is not None:
                notification_queue.stream(accumulated[0])
        return None

    if etype in ("agent.message", "response.output_item.done", "message"):
        item = event.get("item") or event
        text = _extract_text_from_item(item if isinstance(item, dict) else {})
        if text:
            accumulated[0] = text if not accumulated[0] else accumulated[0]
            if text not in accumulated[0]:
                accumulated[0] += text
            if notification_queue is not None:
                notification_queue.stream(accumulated[0])
        return None

    if "tool" in etype and ("call" in etype or "use" in etype):
        tool_counter[0] += 1
        name = event.get("name") or event.get("tool_name") or "tool"
        tool_id = (
            event.get("id")
            or event.get("tool_use_id")
            or event.get("call_id")
            or f"tool-{tool_counter[0]}"
        )
        tool_input = event.get("input") or event.get("arguments") or {}
        if notification_queue is not None:
            notification_queue.register_tool(str(tool_id), str(name))
            notification_queue.tool_update(
                str(tool_id),
                f"Tool: {name}, Input: {tool_input}",
            )
        return None

    if "tool" in etype and "result" in etype:
        tool_id = (
            event.get("tool_use_id")
            or event.get("call_id")
            or event.get("id")
            or f"tool-{tool_counter[0]}"
        )
        result = event.get("content") or event.get("result") or event.get("output") or ""
        if notification_queue is not None:
            notification_queue.tool_update(
                f"{tool_id}:result",
                f"Tool Result: {result}",
            )
        return None

    if etype in ("session.error", "error", "agent.session.error"):
        err = event.get("error") or event
        message = err.get("message") if isinstance(err, dict) else str(err)
        return f"error:{message}"

    if etype in (
        "session.status_idle",
        "agent.session.status.idle",
        "agent.session.turn.completed",
        "response.completed",
    ):
        return "break"

    if etype in ("session.status_running", "agent.session.status.in_progress"):
        if notification_queue is not None:
            notification_queue.ping()
        return None

    # Generic text fields
    for key in ("text", "delta", "content"):
        val = event.get(key)
        if isinstance(val, str) and val and "error" not in etype:
            if key == "delta" or etype.endswith(".delta"):
                accumulated[0] += val
                if notification_queue is not None:
                    notification_queue.stream(accumulated[0])
            break
    return None


def release_bound_session(task_key: str | None) -> None:
    """Stop exec-server and delete the BMA session for a UI task (if any)."""
    key = (task_key or "").strip()
    if not key:
        return
    with _session_lock:
        bound = _bound_sessions.pop(key, None)
    if not bound:
        return
    if bound.exec_proc is not None:
        bound.exec_proc.stop()
    try:
        cfg = load_managed_config()
        client = get_client(cfg["region"], role_arn=cfg["api_role_arn"] or None)
        client.delete_session(bound.session_id)
        logger.info("Released BMA session %s for task %s", bound.session_id, key)
    except Exception as exc:
        logger.warning("Failed to delete BMA session %s: %s", bound.session_id, exc)


def _session_still_usable(client: BmaClient, session_id: str) -> bool:
    try:
        status = client.get_session(session_id)
    except Exception as exc:
        logger.info("Bound session %s not usable (%s)", session_id, exc)
        return False
    state = (status.get("status") or status.get("state") or "").lower()
    if state == "failed":
        return False
    return True


def _get_or_create_bound_session(
    *,
    task_key: str,
    cfg: dict[str, Any],
    client: BmaClient,
    model_name: str | None,
    mcp_servers: list[str] | None,
    skill_list: list[str] | None,
    notification_queue,
) -> tuple[BoundSession, bool]:
    """Return (bound_session, created_new)."""
    model_id = resolve_model_id(model_name)
    with _session_lock:
        existing = _bound_sessions.get(task_key)

    if existing:
        if existing.model_id == model_id and _session_still_usable(
            client, existing.session_id
        ):
            if notification_queue is not None:
                notification_queue.notify(f"Agent session: {existing.session_id}")
            return existing, False
        logger.info(
            "Recreating BMA session for task %s (stale/model change)", task_key
        )
        release_bound_session(task_key)

    body = build_session_body(cfg, model_name=model_name, mcp_names=mcp_servers)
    mcp_env = managed_capabilities.take_mcp_inherited_env()
    logger.info(
        "Creating BMA session model=%s env=%s skills=%s mcp=%s tools=%s task=%s",
        body["agent"]["model"],
        body["environment"]["type"],
        skill_list or [],
        mcp_servers or [],
        [
            t.get("server_label") or t.get("type")
            for t in (body.get("agent") or {}).get("tools") or []
        ],
        task_key,
    )
    session = client.create_session(body)
    session_id = session.get("id") or session.get("session_id")
    environment_id = (
        session.get("environment_id")
        or (session.get("environment") or {}).get("id")
        or ""
    )
    if not session_id:
        raise RuntimeError(f"BMA session create returned no id: {session}")

    exec_proc: ExecServerProcess | None = None
    if environment_id:
        exec_proc = start_exec_server(
            cfg, environment_id=environment_id, extra_env=mcp_env
        )

    bound = BoundSession(
        session_id=session_id,
        environment_id=environment_id,
        exec_proc=exec_proc,
        model_id=model_id,
    )
    with _session_lock:
        _bound_sessions[task_key] = bound

    if notification_queue is not None:
        notification_queue.notify(f"Agent session: {session_id}")
        if skill_list:
            notification_queue.notify(f"Skills attached: {', '.join(skill_list)}")
        if mcp_servers:
            notification_queue.notify(f"MCP selected: {', '.join(mcp_servers)}")
        if exec_proc:
            notification_queue.notify("codex exec-server attached")
        elif environment_id:
            notification_queue.notify(
                "Warning: exec-server not running — tool calls may hang"
            )
    return bound, True


def run_managed_session(
    prompt: str,
    *,
    model_name: str | None = None,
    notification_queue=None,
    system: str | None = None,
    skill_list: list[str] | None = None,
    mcp_servers: list[str] | None = None,
    task_key: str | None = None,
) -> str:
    """Run one turn on a BMA session.

    When ``task_key`` (UI task / runtime_session_id) is provided, the same remote
    session_id and exec-server are reused across turns until the task is deleted
    or the remote session becomes unusable.
    """
    cfg = ensure_managed_resources(model_name=model_name)
    if system:
        cfg = {**cfg, "system": system}

    client = get_client(cfg["region"], role_arn=cfg["api_role_arn"] or None)
    key = (task_key or "").strip() or f"_ephemeral_{time.time_ns()}"
    ephemeral = not (task_key or "").strip()

    mcp_servers = managed_capabilities.augment_mcp_for_skills(
        skill_list, mcp_servers
    )
    bound, created = _get_or_create_bound_session(
        task_key=key,
        cfg=cfg,
        client=client,
        model_name=model_name,
        mcp_servers=mcp_servers,
        skill_list=skill_list,
        notification_queue=notification_queue,
    )

    # First turn on a new session: inject selected skills. Later turns keep the
    # conversation in the remote session — send the user prompt only.
    if created:
        turn_prompt = managed_capabilities.compose_prompt_with_skills(
            prompt, skill_list
        )
    else:
        turn_prompt = prompt

    # Snapshot cursor + ids before submit so we only read this turn's output.
    # Cursor must be envelope last_id from order=asc (not a desc item id).
    prior_items, after_item_id = _list_all_items(client, bound.session_id)
    known_item_ids = {
        item.get("id")
        for item in prior_items
        if isinstance(item, dict) and item.get("id")
    }

    # Ensure exec-server is attached on reused (or previously failed) sessions.
    if bound.environment_id and (
        bound.exec_proc is None or bound.exec_proc.proc.poll() is not None
    ):
        if bound.exec_proc is not None:
            logger.warning("exec-server died; restarting for %s", bound.session_id)
        bound.exec_proc = start_exec_server(
            cfg, environment_id=bound.environment_id
        )
        if bound.exec_proc and notification_queue is not None:
            notification_queue.notify("codex exec-server attached")
        elif notification_queue is not None:
            notification_queue.notify(
                "Warning: exec-server not running — tool calls may hang"
            )

    events = [
        {
            "type": "agent.session.input.message",
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": turn_prompt},
                    ],
                }
            ],
        }
    ]
    try:
        try:
            client.submit_events(bound.session_id, events)
            logger.info(
                "Submitted turn to session %s (task=%s reused=%s)",
                bound.session_id,
                key,
                not created,
            )
            if notification_queue is not None:
                notification_queue.notify("Turn submitted; waiting for result…")
        except requests.exceptions.ReadTimeout:
            logger.warning(
                "submit_events read timed out; polling session/items instead"
            )
            if notification_queue is not None:
                notification_queue.notify(
                    "Submit ack slow; polling session for completion…"
                )
        except requests.exceptions.RequestException as exc:
            logger.warning("submit_events transport error (%s); will poll", exc)
            if notification_queue is not None:
                notification_queue.notify(f"Submit transport issue: {exc}")

        final = _wait_for_turn(
            client,
            bound.session_id,
            after_item_id=after_item_id,
            known_item_ids=known_item_ids,
            notification_queue=notification_queue,
        ) or "(empty response — check exec-server / session items)"

        if notification_queue is not None:
            notification_queue.result(final)
        return final
    except Exception:
        # Drop a broken binding so the next turn can recreate.
        release_bound_session(key)
        raise
    finally:
        if ephemeral:
            release_bound_session(key)
