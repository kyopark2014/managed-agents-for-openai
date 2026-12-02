#!/usr/bin/env python3
"""Provision IAM for Bedrock Managed Agents for OpenAI and write application/config.json."""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from datetime import datetime, timezone
from typing import Any

import boto3
from botocore.exceptions import ClientError

project_name = "managed-agents-fo-openai"
region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
DEFAULT_MODEL_ID = os.environ.get("BMA_MODEL_ID", "openai.gpt-6.1-sol")
DEFAULT_MODEL_NAME = os.environ.get("BMA_MODEL_NAME", "GPT 6.1 Sol")
ROLE_NAME = "BedrockManagedAgentsPreviewInferenceServiceRole"
ROLE_NAME_PREFIX = "BedrockManagedAgentsPreview"

WORKING_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(WORKING_DIR, "application", "config.json")
WORKSPACE_DIR = os.path.join(WORKING_DIR, "application", "workspace")

sts_client = boto3.client("sts", region_name=region)
account_id = str(sts_client.get_caller_identity()["Account"])
iam_client = boto3.client("iam", region_name=region)


def setup_logging() -> logging.Logger:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    return logging.getLogger(__name__)


logger = setup_logging()


def load_config() -> dict[str, Any]:
    if not os.path.isfile(CONFIG_PATH):
        return {}
    with open(CONFIG_PATH, encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def save_config(config: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    logger.info("Wrote config: %s", CONFIG_PATH)


def role_name() -> str:
    cfg = load_config()
    for key in ("bma_api_role_arn", "bma_role_arn"):
        existing = (cfg.get(key) or "").strip()
        name = existing.rsplit("/", 1)[-1] if existing else ""
        if name.startswith(ROLE_NAME_PREFIX):
            return name
    # Docs default name (max 64).
    return ROLE_NAME[:64]


def caller_principal_arn() -> str:
    caller_arn = sts_client.get_caller_identity()["Arn"]
    if ":assumed-role/" in caller_arn:
        parts = caller_arn.split("/")
        return f"arn:aws:iam::{account_id}:role/{parts[1]}"
    return caller_arn


def assume_role_policy() -> dict[str, Any]:
    """Trust bedrock-mantle (session) + local developer AssumeRole (API signing)."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "BmaSessionAssume",
                "Effect": "Allow",
                "Principal": {"Service": "bedrock-mantle.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account_id},
                    "ArnLike": {
                        "aws:SourceArn": f"arn:aws:bedrock-mantle:*:{account_id}:*"
                    },
                },
            },
            {
                "Sid": "LocalDeveloperAssume",
                "Effect": "Allow",
                "Principal": {
                    "AWS": [
                        f"arn:aws:iam::{account_id}:root",
                        caller_principal_arn(),
                    ]
                },
                "Action": "sts:AssumeRole",
            },
        ],
    }


def inline_policy(role_arn: str) -> dict[str, Any]:
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "BmaInference",
                "Effect": "Allow",
                "Action": ["bedrock-mantle:CreateInference"],
                "Resource": "*",
            },
            {
                "Sid": "BmaSessionApi",
                "Effect": "Allow",
                "Action": [
                    "bedrock-mantle:CreateAgentSession",
                    "bedrock-mantle:GetAgentSession",
                    "bedrock-mantle:ListAgentSessions",
                    "bedrock-mantle:CreateAgentSessionEvent",
                    "bedrock-mantle:ListAgentSessionEvents",
                    "bedrock-mantle:ListAgentSessionItems",
                    "bedrock-mantle:DeleteAgentSession",
                    "bedrock-mantle:RegisterEnvironment",
                    "bedrock-mantle:ConnectEnvironment",
                    "bedrock-mantle:ListModels",
                ],
                "Resource": "*",
            },
            {
                "Sid": "SelfAssume",
                "Effect": "Allow",
                "Action": ["sts:AssumeRole"],
                "Resource": role_arn,
            },
            {
                "Sid": "PassSessionRole",
                "Effect": "Allow",
                "Action": ["iam:PassRole"],
                "Resource": role_arn,
                "Condition": {
                    "StringEquals": {
                        "iam:PassedToService": "bedrock-mantle.amazonaws.com"
                    }
                },
            },
            {
                "Sid": "AgentCoreOptional",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:InvokeAgentRuntime",
                    "bedrock-agentcore:StopRuntimeSession",
                    "bedrock-agentcore:InvokeGateway",
                ],
                "Resource": "*",
            },
            {
                "Sid": "Logs",
                "Effect": "Allow",
                "Action": [
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                ],
                "Resource": f"arn:aws:logs:{region}:{account_id}:*",
            },
        ],
    }


def create_or_update_service_role() -> str:
    name = role_name()
    trust = assume_role_policy()
    logger.info("[1/3] Creating/updating IAM role: %s", name)

    try:
        response = iam_client.create_role(
            RoleName=name,
            AssumeRolePolicyDocument=json.dumps(trust),
            Description=f"Bedrock Managed Agents for OpenAI role for {project_name}",
            Tags=[
                {"Key": "Project", "Value": project_name},
                {"Key": "ManagedBy", "Value": "managed-agents-fo-openai/installer.py"},
            ],
        )
        role_arn = response["Role"]["Arn"]
        logger.info("✓ Created role: %s", role_arn)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "EntityAlreadyExists":
            raise
        response = iam_client.get_role(RoleName=name)
        role_arn = response["Role"]["Arn"]
        iam_client.update_assume_role_policy(
            RoleName=name,
            PolicyDocument=json.dumps(trust),
        )
        logger.info("✓ Reused existing role: %s", role_arn)

    policy_name = f"{project_name}-bma-policy"
    iam_client.put_role_policy(
        RoleName=name,
        PolicyName=policy_name,
        PolicyDocument=json.dumps(inline_policy(role_arn)),
    )
    logger.info("✓ Attached inline policy: %s", policy_name)
    return role_arn


def sync_skills_from_agent_skills() -> None:
    src_root = os.path.abspath(
        os.path.join(WORKING_DIR, "..", "agent-skills", "application")
    )
    src_skills = os.path.join(src_root, "skills")
    dst_skills = os.path.join(WORKING_DIR, "application", "skills")
    if not os.path.isdir(src_skills):
        logger.warning("agent-skills skills dir not found: %s", src_skills)
        return

    os.makedirs(dst_skills, exist_ok=True)
    copied = 0
    for name in sorted(os.listdir(src_skills)):
        src = os.path.join(src_skills, name)
        dst = os.path.join(dst_skills, name)
        if not os.path.isdir(src):
            if os.path.isfile(src):
                shutil.copy2(src, dst)
                copied += 1
            continue
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        copied += 1

    src_list = os.path.join(src_root, "skills.list")
    dst_list = os.path.join(WORKING_DIR, "application", "skills.list")
    if os.path.isfile(src_list):
        shutil.copy2(src_list, dst_list)
        logger.info("✓ Synced skills.list from agent-skills")
    logger.info("✓ Synced %s skill package(s) from agent-skills", copied)


def prepare_workspace() -> str:
    logger.info("[2/3] Preparing self-hosted workspace")
    skills = os.path.join(WORKSPACE_DIR, "skills")
    os.makedirs(skills, exist_ok=True)
    sync_skills_from_agent_skills()
    # Seed capability dir with local skills for BMA discovery
    app_skills = os.path.join(WORKING_DIR, "application", "skills")
    if os.path.isdir(app_skills):
        for name in os.listdir(app_skills):
            src = os.path.join(app_skills, name)
            dst = os.path.join(skills, name)
            if not os.path.isdir(src) or not os.path.isfile(
                os.path.join(src, "SKILL.md")
            ):
                continue
            if os.path.isdir(dst):
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
    logger.info("✓ Workspace: %s", WORKSPACE_DIR)
    return WORKSPACE_DIR


def resolve_codex_path() -> str:
    env_path = (os.environ.get("BMA_CODEX_PATH") or "").strip()
    if env_path and os.path.isfile(env_path):
        return env_path
    candidates = [
        os.path.join(WORKING_DIR, "bin", "codex"),
        shutil.which("codex") or "",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    logger.warning(
        "codex binary not found. Install Codex CLI ≥ 0.154.0 and set bma_codex_path "
        "in config.json (or BMA_CODEX_PATH). Self-hosted tool execution needs "
        "`codex exec-server`."
    )
    return ""


def write_application_config(role_arn: str, workspace: str) -> None:
    logger.info("[3/3] Writing application/config.json")
    cfg = load_config()
    # Drop Claude-specific keys if copied from sibling project.
    for key in list(cfg.keys()):
        if key.startswith("claude_managed_"):
            cfg.pop(key, None)

    codex_path = resolve_codex_path()
    endpoint = f"https://bedrock-mantle.{region}.api.aws"
    cfg.update(
        {
            "projectName": project_name,
            "accountId": account_id,
            "region": region,
            "local_auth_bypass": True,
            "default_model": DEFAULT_MODEL_NAME,
            "default_bma_model_id": DEFAULT_MODEL_ID,
            "bma_endpoint": endpoint,
            "bma_environment_type": "self_hosted",
            "bma_workspace_directory": workspace,
            "bma_capability_directories": [os.path.join(workspace, "skills")],
            "bma_role_arn": role_arn,
            "bma_api_role_arn": role_arn,
            "bma_system": (
                "You are a helpful autonomous coding assistant running on "
                "Amazon Bedrock Managed Agents for OpenAI."
            ),
            "bma_codex_path": codex_path,
            "installed_at": datetime.now(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
        }
    )
    save_config(cfg)


def main() -> None:
    logger.info("=== Bedrock Managed Agents for OpenAI installer ===")
    logger.info("Account=%s Region=%s Project=%s", account_id, region, project_name)

    role_arn = create_or_update_service_role()
    logger.info("Waiting for IAM role to become assumable…")
    time.sleep(5)
    workspace = prepare_workspace()
    write_application_config(role_arn, workspace)

    logger.info("")
    logger.info("Install complete.")
    logger.info("  role_arn  = %s", role_arn)
    logger.info("  workspace = %s", workspace)
    logger.info("  endpoint  = https://bedrock-mantle.%s.api.aws", region)
    logger.info("  model     = %s", DEFAULT_MODEL_ID)
    logger.info("")
    logger.info("Next:")
    logger.info("  pip install -r requirements.txt")
    logger.info("  # Ensure Codex CLI ≥ 0.154.0 is available (bma_codex_path)")
    logger.info("  ./run_local.sh")
    logger.info("  open http://localhost:8501")


if __name__ == "__main__":
    main()
