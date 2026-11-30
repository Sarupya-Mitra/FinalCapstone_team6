"""
LangChain chat-model factory for the agentic (LangGraph) parts of the system.

    from agent.llm import get_chat_model
    model = get_chat_model().bind_tools([...])

The returned model follows AI_PROVIDER (local / openrouter / foundry), exactly
like agent/client.py, and carries a TelemetryCallback so every LLM call and
tool call it makes is recorded in agent_steps.
"""
import time
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel

from agent import config, telemetry


class TelemetryCallback(BaseCallbackHandler):
    """Records LangChain LLM and tool calls via agent.telemetry."""

    def __init__(self) -> None:
        self._started: dict[UUID, tuple[float, str]] = {}

    # ----- LLM -----
    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self._started[run_id] = (time.perf_counter(), "chat_model")

    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        self._started[run_id] = (time.perf_counter(), "llm")

    def on_llm_end(self, response, *, run_id, **kwargs):
        started, _ = self._started.pop(run_id, (time.perf_counter(), ""))
        prompt_tokens, completion_tokens = _usage(response)
        tool_calls = _tool_call_names(response)
        telemetry.record_step(
            "llm", "chat_model", "success",
            latency_ms=_ms(started),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            metadata={"tool_calls": tool_calls} if tool_calls else None,
        )

    def on_llm_error(self, error, *, run_id, **kwargs):
        started, _ = self._started.pop(run_id, (time.perf_counter(), ""))
        telemetry.record_step(
            "llm", "chat_model", _error_status(error),
            latency_ms=_ms(started), error_message=str(error),
        )

    # ----- Tools -----
    def on_tool_start(self, serialized, input_str, *, run_id, **kwargs):
        name = (serialized or {}).get("name") or kwargs.get("name") or "tool"
        self._started[run_id] = (time.perf_counter(), name)

    def on_tool_end(self, output, *, run_id, **kwargs):
        started, name = self._started.pop(run_id, (time.perf_counter(), "tool"))
        telemetry.record_step("tool", name, "success", latency_ms=_ms(started))

    def on_tool_error(self, error, *, run_id, **kwargs):
        started, name = self._started.pop(run_id, (time.perf_counter(), "tool"))
        telemetry.record_step(
            "tool", name, "failed", latency_ms=_ms(started), error_message=str(error)
        )


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _error_status(error: BaseException) -> str:
    name = type(error).__name__.lower()
    if "ratelimit" in name:
        return "rate_limited"
    if "timeout" in name:
        return "timeout"
    return "failed"


def _usage(response) -> tuple[int | None, int | None]:
    """Token usage from a LangChain LLMResult (provider formats differ)."""
    for generations in response.generations or []:
        for generation in generations:
            meta = getattr(getattr(generation, "message", None), "usage_metadata", None)
            if meta:
                return meta.get("input_tokens"), meta.get("output_tokens")
    usage = (response.llm_output or {}).get("token_usage") or {}
    return usage.get("prompt_tokens"), usage.get("completion_tokens")


def _tool_call_names(response) -> list[str]:
    names = []
    for generations in response.generations or []:
        for generation in generations:
            message = getattr(generation, "message", None)
            for call in getattr(message, "tool_calls", None) or []:
                names.append(call.get("name"))
    return names


def get_chat_model(temperature: float = 0, **kwargs) -> BaseChatModel:
    """A LangChain chat model for the active AI_PROVIDER, with telemetry attached."""
    from langchain_openai import AzureChatOpenAI, ChatOpenAI

    if not config.AI_BASE_URL or not config.AI_MODEL:
        raise ValueError(f"AI provider '{config.AI_PROVIDER}' is not configured")
    if config.AI_KEY_REQUIRED and not config.AI_API_KEY:
        raise ValueError(f"AI provider '{config.AI_PROVIDER}' API key is not configured")

    common = {
        "temperature": temperature,
        "timeout": config.AI_TIMEOUT,
        # The OpenAI SDK retries 429 (and 5xx / connection errors) with
        # exponential backoff and honours Azure's retry-after-ms / Retry-After.
        "max_retries": max(1, config.AI_RATE_LIMIT_RETRIES),
        # Azure reserves max_tokens against the tokens-per-minute quota
        "max_tokens": config.AI_AGENT_MAX_TOKENS,
        "callbacks": [TelemetryCallback()],
        **kwargs,
    }

    if config.AI_PROVIDER == "foundry" and "/openai/deployments/" in config.AI_BASE_URL:
        # Classic Azure OpenAI deployment URL + api-version
        endpoint, deployment = config.AI_BASE_URL.split("/openai/deployments/", 1)
        return AzureChatOpenAI(
            azure_endpoint=endpoint,
            azure_deployment=deployment.strip("/"),
            api_version=config.AI_API_VERSION,
            api_key=config.AI_API_KEY,
            **common,
        )

    extra = {}
    if config.AI_PROVIDER == "openrouter":
        extra["default_headers"] = {
            "HTTP-Referer": config.OPENROUTER_SITE_URL,
            "X-Title": config.OPENROUTER_APP_NAME,
        }
    elif config.AI_PROVIDER == "foundry":
        # Azure v1 API (OpenAI-compatible): the key works as a bearer token,
        # the api-key header is sent too for endpoints that expect it.
        extra["default_headers"] = {"api-key": config.AI_API_KEY}
        if config.AI_API_VERSION:
            extra["default_query"] = {"api-version": config.AI_API_VERSION}

    return ChatOpenAI(
        model=config.AI_MODEL,
        base_url=config.AI_BASE_URL,
        # Local servers ignore the key, but the OpenAI client requires one
        api_key=config.AI_API_KEY or "not-needed",
        **extra,
        **common,
    )
