"""
Thin OpenAI-compatible chat-completions client (stdlib only).
Works with the local, openrouter and foundry providers (see agent/config.py).

All failures are raised as AIAgentError with a `run_status` that matches the
extraction_runs.status constraint: 'failed', 'timeout' or 'rate_limited'.
Error messages never contain the API key.
"""
import email.utils
import json
import random
import re
import socket
import time
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request

from agent import config, telemetry


class AIAgentError(Exception):
    def __init__(self, message: str, run_status: str = "failed"):
        super().__init__(message)
        self.run_status = run_status


class RateLimitError(AIAgentError):
    """HTTP 429 from the provider; `retry_after` is the server's requested wait (s), if any."""

    def __init__(self, retry_after: float | None = None):
        super().__init__("AI provider rate limit reached", "rate_limited")
        self.retry_after = retry_after


# Patched in tests so retries do not really sleep
_sleep = time.sleep


def _retry_after_seconds(headers) -> float | None:
    """Wait requested by the server: Azure's retry-after-ms, else Retry-After (seconds or HTTP date)."""
    if not headers:
        return None
    try:
        headers = {str(k).lower(): v for k, v in headers.items()}
        ms = headers.get("retry-after-ms")
        if ms is not None:
            return max(0.0, float(ms) / 1000)
        value = headers.get("retry-after")
        if value is None:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            when = email.utils.parsedate_to_datetime(value)
            return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def _rate_limit_wait(attempt: int, retry_after: float | None) -> float | None:
    """Seconds to wait before retry number `attempt` (0-based), or None to give up."""
    if attempt >= config.AI_RATE_LIMIT_RETRIES:
        return None
    if retry_after is not None:
        # A little slack so the quota window has really rolled over
        wait = retry_after + random.uniform(0.1, 0.5)
    else:
        wait = 2 ** (attempt + 1) + random.uniform(0, 1)
    return wait if wait <= config.AI_RATE_LIMIT_MAX_WAIT else None


def _endpoint_url() -> str:
    url = f"{config.AI_BASE_URL}/chat/completions"
    if config.AI_API_VERSION:
        url += "?" + urllib.parse.urlencode({"api-version": config.AI_API_VERSION})
    return url


def _headers() -> dict:
    headers = {"Content-Type": "application/json"}
    if config.AI_PROVIDER == "foundry":
        # Azure uses an api-key header instead of a bearer token
        headers["api-key"] = config.AI_API_KEY
    elif config.AI_API_KEY:
        headers["Authorization"] = f"Bearer {config.AI_API_KEY}"
    if config.AI_PROVIDER == "openrouter":
        headers["HTTP-Referer"] = config.OPENROUTER_SITE_URL
        headers["X-Title"] = config.OPENROUTER_APP_NAME
    return headers


def chat_completion(
    messages: list[dict], max_tokens: int = 2000, step_name: str = "chat_completion",
    model: str | None = None,
) -> str:
    """
    Send a chat request to the configured provider and return the assistant text.

    Every call (successful or not) is recorded as an 'llm' step in
    agent_steps with latency and token usage; see agent/telemetry.py.
    """
    usage: dict = {}
    started = time.perf_counter()
    try:
        content = _request_with_retry(messages, max_tokens, usage, model)
    except AIAgentError as e:
        telemetry.record_step(
            "llm", step_name, e.run_status,
            latency_ms=_elapsed_ms(started),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            error_message=str(e),
        )
        raise
    telemetry.record_step(
        "llm", step_name, "success",
        latency_ms=_elapsed_ms(started),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
    )
    return content


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _request_with_retry(messages: list[dict], max_tokens: int, usage: dict, model: str | None) -> str:
    """_request_completion, retried on HTTP 429 (see _rate_limit_wait). Other errors fail at once."""
    attempt = 0
    while True:
        try:
            return _request_completion(messages, max_tokens, usage, model)
        except RateLimitError as e:
            wait = _rate_limit_wait(attempt, e.retry_after)
            if wait is None:
                if attempt:
                    raise AIAgentError(
                        f"AI provider rate limit reached (gave up after {attempt} retries)", "rate_limited"
                    ) from None
                raise
            attempt += 1
            _sleep(wait)


def _request_completion(messages: list[dict], max_tokens: int, usage: dict, model: str | None = None) -> str:
    """Perform the HTTP call; fills `usage` with token counts when reported."""
    if not config.AI_BASE_URL or not config.AI_MODEL:
        raise AIAgentError(f"AI provider '{config.AI_PROVIDER}' is not configured")
    if config.AI_KEY_REQUIRED and not config.AI_API_KEY:
        raise AIAgentError(f"AI provider '{config.AI_PROVIDER}' API key is not configured")

    payload = {
        "model": model or config.AI_MODEL,
        "messages": messages,
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    request = urllib.request.Request(
        _endpoint_url(),
        data=json.dumps(payload).encode("utf-8"),
        headers=_headers(),
        method="POST",
    )

    try:
        with urllib.request.urlopen(
            request, timeout=config.AI_TIMEOUT
        ) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimitError(_retry_after_seconds(e.headers)) from None
        if e.code in (401, 403):
            raise AIAgentError("AI provider rejected the API credentials") from None
        if e.code == 402:
            raise AIAgentError("AI provider account has insufficient credits") from None
        if e.code in (408, 504):
            raise AIAgentError("AI provider request timed out", "timeout") from None
        raise AIAgentError(f"AI provider returned HTTP {e.code}") from None
    except (TimeoutError, socket.timeout):
        raise AIAgentError("AI provider request timed out", "timeout") from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            raise AIAgentError("AI provider request timed out", "timeout") from None
        raise AIAgentError("AI provider is unreachable") from None
    except (ValueError, UnicodeDecodeError):
        raise AIAgentError("AI provider returned an invalid response") from None

    if isinstance(body, dict) and isinstance(body.get("usage"), dict):
        for key in ("prompt_tokens", "completion_tokens"):
            if isinstance(body["usage"].get(key), int):
                usage[key] = body["usage"][key]

    # OpenRouter can report upstream errors inside a 200 response
    if isinstance(body, dict) and body.get("error"):
        error = body["error"] if isinstance(body["error"], dict) else {}
        if error.get("code") == 429:
            raise RateLimitError()
        raise AIAgentError(
            f"AI provider error: {str(error.get('message', 'unknown'))[:200]}"
        )

    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise AIAgentError("AI provider returned no completion") from None

    if not content or not content.strip():
        raise AIAgentError("AI provider returned an empty completion")
    return content


def parse_json_response(content: str):
    """Parse JSON from model output, tolerating ```json fences / extra prose."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.I)
    try:
        return json.loads(text)
    except ValueError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except ValueError:
            pass
    raise AIAgentError("AI response was not valid JSON")
