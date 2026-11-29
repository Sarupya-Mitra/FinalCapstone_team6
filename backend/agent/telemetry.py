"""
Observability for the AI agent: records runs and steps in
agent_runs / agent_steps (see sql/migrations/001_agent_observability.sql).

    with agent_run("extraction", invoice_id=42):
        chat_completion(...)          # recorded as an 'llm' step of run 42
        record_step("tool", "verify_vendor", "success", latency_ms=12)

Telemetry must never break the business flow: every database error is
caught and logged, and the caller's own exceptions always propagate.
Prompts and invoice contents are never written here.
"""
import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal

from agent import config
from app.core.config import settings
from app.db.database import get_connection_db

logger = logging.getLogger(__name__)

_current_run_id: ContextVar[int | None] = ContextVar("agent_run_id", default=None)

STEP_STATUSES = {"success", "failed", "timeout", "rate_limited"}


def enabled() -> bool:
    return bool(settings.AI_TELEMETRY_ENABLED)


def current_run_id() -> int | None:
    return _current_run_id.get()


def estimate_cost(prompt_tokens: int | None, completion_tokens: int | None) -> Decimal:
    """USD cost from the configured per-1M-token prices of the active provider."""
    cost = (
        Decimal(str(prompt_tokens or 0)) * Decimal(str(settings.AI_COST_INPUT_PER_1M_TOKENS))
        + Decimal(str(completion_tokens or 0)) * Decimal(str(settings.AI_COST_OUTPUT_PER_1M_TOKENS))
    ) / Decimal(1_000_000)
    return cost.quantize(Decimal("0.000001"))


def _execute(query: str, params: tuple, fetch: bool = False):
    """Run one statement on a short-lived autocommit connection."""
    conn = get_connection_db()
    try:
        conn.autocommit = True
        with conn.cursor() as cursor:
            # Telemetry runs beside business transactions on its own
            # connection: never let it wait long on a lock they hold.
            cursor.execute("SET lock_timeout = '2s'; SET statement_timeout = '5s'")
            cursor.execute(query, params)
            return cursor.fetchone() if fetch else None
    finally:
        conn.close()


def record_step(
    step_type: str,
    name: str,
    status: str,
    latency_ms: int | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    error_message: str | None = None,
    metadata: dict | None = None,
) -> None:
    """Record one LLM or tool call; attached to the active run if any."""
    if not enabled():
        return
    if status not in STEP_STATUSES:
        status = "failed"
    try:
        cost = estimate_cost(prompt_tokens, completion_tokens) if step_type == "llm" else None
        _execute(
            """
            INSERT INTO agent_steps (
                run_id, step_type, name, provider, model_name, status,
                latency_ms, prompt_tokens, completion_tokens, cost_usd,
                error_message, metadata
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            """,
            (
                current_run_id(), step_type, name[:100],
                config.AI_PROVIDER if step_type == "llm" else None,
                config.AI_MODEL if step_type == "llm" else None,
                status, latency_ms, prompt_tokens, completion_tokens, cost,
                (error_message or None) and error_message[:1000],
                json.dumps(metadata, default=str) if metadata else None,
            ),
        )
    except Exception as e:  # never let telemetry break the request
        logger.warning("Telemetry: could not record step %s: %s", name, e)


def _start_run(run_type: str, invoice_id: int | None) -> int | None:
    try:
        row = _execute(
            """
            INSERT INTO agent_runs (invoice_id, run_type, provider, model_name)
            VALUES (%s, %s, %s, %s)
            RETURNING run_id
            """,
            (invoice_id, run_type, config.AI_PROVIDER, config.AI_MODEL),
            fetch=True,
        )
        return row[0] if row else None
    except Exception as e:
        logger.warning("Telemetry: could not start run %s: %s", run_type, e)
        return None


def _finish_run(run_id: int, status: str, duration_ms: int, error: str | None) -> None:
    """Close the run and roll its steps up into totals."""
    try:
        _execute(
            """
            UPDATE agent_runs r
            SET status            = %s,
                finished_at       = now(),
                duration_ms       = %s,
                error_message     = %s,
                llm_calls         = s.llm_calls,
                tool_calls        = s.tool_calls,
                prompt_tokens     = s.prompt_tokens,
                completion_tokens = s.completion_tokens,
                cost_usd          = s.cost_usd
            FROM (
                SELECT COUNT(*) FILTER (WHERE step_type = 'llm')  AS llm_calls,
                       COUNT(*) FILTER (WHERE step_type = 'tool') AS tool_calls,
                       COALESCE(SUM(prompt_tokens), 0)            AS prompt_tokens,
                       COALESCE(SUM(completion_tokens), 0)        AS completion_tokens,
                       COALESCE(SUM(cost_usd), 0)                 AS cost_usd
                FROM agent_steps
                WHERE run_id = %s
            ) s
            WHERE r.run_id = %s
            """,
            (status, duration_ms, (error or None) and error[:1000], run_id, run_id),
        )
    except Exception as e:
        logger.warning("Telemetry: could not finish run %s: %s", run_id, e)


@contextmanager
def agent_run(run_type: str, invoice_id: int | None = None):
    """Group the LLM/tool steps of one AI task. Yields the run_id (or None)."""
    if not enabled():
        yield None
        return

    run_id = _start_run(run_type, invoice_id)
    token = _current_run_id.set(run_id)
    started = time.perf_counter()
    status, error = "success", None
    try:
        yield run_id
    except BaseException as e:
        status, error = "failed", str(e)
        raise
    finally:
        _current_run_id.reset(token)
        if run_id is not None:
            _finish_run(run_id, status, int((time.perf_counter() - started) * 1000), error)
