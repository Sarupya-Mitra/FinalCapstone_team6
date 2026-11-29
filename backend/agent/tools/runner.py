"""
Runs the Phase 2 controls for one invoice and stores the results.

Every control is deterministic Python + raw SQL. Each run is recorded as a
'tool' step in agent_steps. A control that crashes never passes silently:
it is reported as a warning so the approver knows it did not run.
"""
import json
import logging
import time

from agent import telemetry
from agent.client import AIAgentError
from agent.rag.embeddings import EmbeddingError
from app.core.config import settings
from agent.tools.authenticity import check_authenticity
from agent.tools.common import Check
from agent.tools.context import load_invoice_context
from agent.tools.duplicates import check_duplicates
from agent.tools.history import detect_anomalies, get_vendor_history
from agent.tools.matching import match_purchase_order, three_way_match
from agent.tools.policy import check_policy_rules
from agent.tools.budget import check_budget
from agent.tools.risk import calculate_risk_score
from agent.tools.vendor import verify_vendor

logger = logging.getLogger(__name__)


def _run(name: str, check_type: str, fn) -> Check:
    started = time.perf_counter()
    try:
        check = fn()
        status, error = "success", None
    except Exception as e:  # a broken control must be visible, not a pass
        logger.exception("Control %s failed", name)
        check = Check(check_type, "warning", f"The {check_type.replace('_', ' ')} check could not run.")
        status, error = "failed", str(e)
    telemetry.record_step(
        "tool", name, status,
        latency_ms=int((time.perf_counter() - started) * 1000),
        error_message=error,
        metadata={"result": check.result},
    )
    return check


def verification_controls(cursor, ctx: dict) -> list[dict]:
    """Verification agent: who sent it, is it genuine, is it new, is it normal."""
    invoice_id = ctx["invoice"]["invoice_id"]
    checks = [
        _run("verify_vendor", "vendor_verification", lambda: verify_vendor(ctx)),
        _run("check_duplicates", "semantic_duplicate", lambda: check_duplicates(cursor, ctx)),
        _run(
            "get_vendor_history",
            "anomaly",
            lambda: detect_anomalies(ctx, get_vendor_history(cursor, ctx["invoice"]["vendor_id"], invoice_id)),
        ),
        _run("check_authenticity", "authenticity", lambda: check_authenticity(ctx)),
    ]
    return [c.as_dict() for c in checks]


def compliance_controls(cursor, ctx: dict) -> list[dict]:
    """Compliance agent: was it ordered, was it delivered, does policy allow it."""
    checks = [
        _run("match_purchase_order", "po_match", lambda: match_purchase_order(ctx)),
        _run("three_way_match", "three_way_match", lambda: three_way_match(ctx)),
        _run("check_policy_rules", "policy", lambda: check_policy_rules(cursor, ctx)),
        _run("check_budget", "budget", lambda: check_budget(cursor, ctx)),
    ]
    return [c.as_dict() for c in checks]


def run_verification(cursor, invoice_id: int, ctx: dict | None = None) -> list[dict]:
    """All deterministic controls for an invoice, as check dicts."""
    ctx = ctx or load_invoice_context(cursor, invoice_id)
    return verification_controls(cursor, ctx) + compliance_controls(cursor, ctx)


def run_policy_review(cursor, ctx: dict) -> dict | None:
    """Advisory RAG policy review; skipped (never fatal) when unavailable."""
    if not settings.AI_POLICY_REVIEW_ENABLED:
        return None
    # Imported here: policy_review uses agent.tools helpers (avoids a cycle)
    from agent.policy_review import review_against_policy

    try:
        check = review_against_policy(cursor, ctx)
    except (AIAgentError, EmbeddingError, ValueError) as e:
        logger.warning("Policy review skipped: %s", e)
        return None
    if check is None:
        return None
    result = check.as_dict()
    result["source"] = "ai"
    return result


def mark_base_checks(checks: list[dict]) -> list[dict]:
    """Tag the original checks with source/flags so risk scoring can use them."""
    for check in checks:
        check.setdefault("evidence", None)
        if "source" not in check:
            check["source"] = "ai" if check["details"].startswith("[AI advisory]") else "rule"
        flags = set(check.get("flags") or [])
        if check["check_type"] == "duplicate" and check["result"] == "fail":
            flags.add("exact_duplicate")
        check["flags"] = sorted(flags)
    return checks


def store_checks(cursor, invoice_id: int, checks: list[dict]) -> None:
    for check in checks:
        cursor.execute(
            """
            INSERT INTO invoice_checks (invoice_id, check_type, result, details, evidence, source)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s)
            """,
            (
                invoice_id, check["check_type"], check["result"], check["details"],
                json.dumps(check["evidence"], default=str) if check.get("evidence") else None,
                check.get("source", "rule"),
            ),
        )


def store_risk(cursor, invoice_id: int, risk: dict, briefing: str | None = None,
               briefing_source: str | None = None, investigations: list | None = None,
               agent_run_id: int | None = None) -> None:
    cursor.execute(
        """
        INSERT INTO risk_assessments (invoice_id, score, level, review_tier, factors, summary,
                                      rules_version, briefing, briefing_source, investigations,
                                      agent_run_id)
        VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s::jsonb, %s)
        """,
        (invoice_id, risk["score"], risk["level"], risk["review_tier"],
         json.dumps(risk["factors"]), risk["summary"], risk["rules_version"],
         briefing, briefing_source, json.dumps(investigations or [], default=str), agent_run_id),
    )
    cursor.execute(
        """
        UPDATE invoices
        SET risk_score = %s, risk_level = %s, review_tier = %s
        WHERE invoice_id = %s
        """,
        (risk["score"], risk["level"], risk["review_tier"], invoice_id),
    )


def assess_invoice(cursor, invoice_id: int, base_checks: list[dict]) -> tuple[list[dict], dict]:
    """
    Run the Phase 2 controls, score the risk over ALL checks and store both.
    Returns (all_checks, risk). Runs inside the caller's transaction.
    """
    with telemetry.agent_run("verification", invoice_id=invoice_id):
        ctx = load_invoice_context(cursor, invoice_id)
        checks = mark_base_checks(base_checks) + run_verification(cursor, invoice_id, ctx)
        advisory = run_policy_review(cursor, ctx)
        if advisory:
            checks.append(advisory)
        risk = calculate_risk_score(checks)  # advisory (ai) checks never score
        store_checks(cursor, invoice_id, checks)
        store_risk(cursor, invoice_id, risk)
    return checks, risk
