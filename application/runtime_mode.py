import logging

logger = logging.getLogger("runtime_mode")

BACKEND_MODE = "bedrock-managed-agents-openai"


def backend_mode_label() -> str:
    return BACKEND_MODE


def ensure_local_backend() -> None:
    logger.info("Agent backend: Bedrock Managed Agents for OpenAI")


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
    from application import chat

    return chat.run_agent(
        prompt=prompt,
        user_id=user_id,
        mcp_servers=mcp_servers,
        model_name=model_name,
        runtime_session_id=runtime_session_id,
        notification_queue=notification_queue,
        skill_list=skill_list,
        guardrail_enabled=guardrail_enabled,
        llm_gateway_enabled=llm_gateway_enabled,
        memory_enabled=memory_enabled,
        files=files,
    )
