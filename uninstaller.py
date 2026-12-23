#!/usr/bin/env python3
"""Delete IAM resources created by installer.py and clear BMA IDs from config."""

from __future__ import annotations

import argparse
import json
import logging
import os
from typing import Any

import boto3
from botocore.exceptions import ClientError

project_name = "managed-agents-for-openai"
region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
ROLE_NAME_PREFIX = "BedrockManagedAgentsPreview"

WORKING_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(WORKING_DIR, "application", "config.json")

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
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def role_name_from_arn(role_arn: str) -> str | None:
    if not role_arn:
        return None
    return role_arn.rsplit("/", 1)[-1]


def delete_inline_policies(role_name: str) -> None:
    try:
        paginator = iam_client.get_paginator("list_role_policies")
        for page in paginator.paginate(RoleName=role_name):
            for policy_name in page.get("PolicyNames", []):
                iam_client.delete_role_policy(RoleName=role_name, PolicyName=policy_name)
                logger.info("  ✓ Deleted inline policy: %s", policy_name)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchEntity":
            logger.warning("Could not list/delete inline policies: %s", exc)


def detach_managed_policies(role_name: str) -> None:
    try:
        paginator = iam_client.get_paginator("list_attached_role_policies")
        for page in paginator.paginate(RoleName=role_name):
            for policy in page.get("AttachedPolicies", []):
                arn = policy["PolicyArn"]
                iam_client.detach_role_policy(RoleName=role_name, PolicyArn=arn)
                logger.info("  ✓ Detached managed policy: %s", arn)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchEntity":
            logger.warning("Could not detach managed policies: %s", exc)


def delete_service_role(role_arn: str | None) -> None:
    logger.info("[1/1] Deleting IAM service role")
    name = role_name_from_arn(role_arn or "")
    if not name:
        logger.info("  No role ARN in config; skipping")
        return
    if not name.startswith(ROLE_NAME_PREFIX):
        logger.warning(
            "  Role %s does not match expected prefix; skipping for safety", name
        )
        return

    try:
        delete_inline_policies(name)
        detach_managed_policies(name)
        iam_client.delete_role(RoleName=name)
        logger.info("  ✓ Deleted role: %s", name)
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "NoSuchEntity":
            logger.info("  Role already gone: %s", name)
        else:
            logger.error("  Failed to delete role %s: %s", name, exc)


def clear_imported_managed_agent_gateway_keys(cfg: dict[str, Any]) -> list[str]:
    """Drop locally imported agent-gateway Gateway keys (Gateway itself stays in CMA)."""
    removed: list[str] = []
    for key in list(cfg):
        if key.startswith("agentcore_managed_agent_gateway_") or key.startswith(
            "agentcore_websearch_gateway_"
        ) or key.startswith("agentcore_use_vault_gateway_"):
            cfg.pop(key, None)
            removed.append(key)
    for key in (
        "agentcore_managed_agent_use_vault_target_id",
        "agentcore_managed_agent_websearch_target_id",
        "use_vault_mcp_runtime_arn",
        "use_vault_mcp_url",
        "use_vault_mcp_region",
        "use_vault_actor_id",
    ):
        if key in cfg:
            cfg.pop(key, None)
            removed.append(key)
    return removed


def clear_config_ids() -> None:
    cfg = load_config()
    for key in (
        "bma_role_arn",
        "bma_api_role_arn",
        "bma_runtime_arn",
        "claude_managed_role_arn",
        "claude_managed_api_role_arn",
        "claude_managed_agent_id",
        "claude_managed_environment_id",
    ):
        if key in cfg:
            cfg[key] = ""
    removed = clear_imported_managed_agent_gateway_keys(cfg)
    cfg.pop("installed_at", None)
    save_config(cfg)
    logger.info("Cleared BMA role IDs from %s", CONFIG_PATH)
    if removed:
        logger.info(
            "Cleared %s imported agent-gateway Gateway key(s) "
            "(AWS Gateway not deleted — owned by claude-managed-agent)",
            len(removed),
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Uninstall Bedrock Managed Agents for OpenAI resources"
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip confirmation prompt",
    )
    args = parser.parse_args()

    cfg = load_config()
    role_arn = (
        cfg.get("bma_role_arn") or cfg.get("claude_managed_role_arn") or ""
    ).strip()
    gateway_id = (
        cfg.get("agentcore_managed_agent_gateway_id")
        or cfg.get("agentcore_websearch_gateway_id")
        or ""
    )

    logger.info("=== Bedrock Managed Agents for OpenAI uninstaller ===")
    logger.info("Account=%s Region=%s", account_id, region)
    logger.info("role_arn=%s", role_arn or "(none)")
    logger.info(
        "agent-gateway gateway=%s (imported; will clear local config only)",
        gateway_id or "(none)",
    )

    if not args.yes:
        answer = input("Delete IAM role and clear config IDs? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            logger.info("Aborted")
            return

    delete_service_role(role_arn)
    clear_config_ids()
    logger.info("Uninstall complete.")
    logger.info(
        "Note: shared AgentCore Gateway ``agent-gateway`` is owned by "
        "claude-managed-agent — use that project's uninstaller to delete it."
    )
    logger.info(
        "Note: workspace files under application/workspace are kept. Remove manually if needed."
    )


if __name__ == "__main__":
    main()
