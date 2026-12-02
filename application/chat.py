"""Chat adapter: local UI → Bedrock Managed Agents for OpenAI."""

from __future__ import annotations

import logging

from application import bma_agent

logger = logging.getLogger("chat")

model_name = bma_agent.DEFAULT_MODEL_NAME
user_id = "agent"


def update(
    userId=None,
    modelName=None,
    debugMode=None,
    guardrailEnabled=None,
    llmGatewayEnabled=None,
    memoryEnabled=None,
):
    global model_name, user_id
    if (
        userId is not None
        and modelName is None
        and isinstance(userId, str)
        and ("GPT" in userId or "Claude" in userId or userId.startswith("openai."))
    ):
        modelName = userId
        userId = None
    if userId is not None:
        user_id = userId
    if modelName is not None:
        model_name = modelName
    _ = (debugMode, guardrailEnabled, llmGatewayEnabled, memoryEnabled)


def run_agent(
    prompt,
    user_id,
    mcp_servers,
    model_name,
    runtime_session_id,
    notification_queue=None,
    skill_list=None,
    guardrail_enabled=None,
    llm_gateway_enabled=None,
    memory_enabled=None,
    files=None,
):
    """Sync entry used by FastAPI routes."""
    update(
        userId=user_id,
        modelName=model_name,
        debugMode="Enable",
        guardrailEnabled=guardrail_enabled,
        llmGatewayEnabled=llm_gateway_enabled,
        memoryEnabled=memory_enabled,
    )
    text_prompt = prompt or ""
    if files:
        text_prompt = (
            f"{text_prompt}\n\n[Attached file refs: {', '.join(files)}]"
        ).strip()

    if notification_queue is not None:
        notification_queue.reset()

    result = bma_agent.run_managed_session(
        text_prompt,
        model_name=model_name,
        notification_queue=notification_queue,
        skill_list=skill_list or [],
        mcp_servers=mcp_servers or [],
        task_key=runtime_session_id,
    )
    return result, []
