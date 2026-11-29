"""
The invoice review graph (LangGraph), run when a clerk submits an invoice.

    START
      -> verification_agent   vendor, duplicates, anomalies, authenticity  (deterministic)
      -> compliance_agent     PO match, three-way match, policy rules       (deterministic)
      -> risk_assessment      calculate_risk_score                          (deterministic)
      -> orchestrator <-> tools   LLM chooses read-only investigations and
                                  may escalate (never de-escalate)
      -> finalize             briefing for the approver, final review tier
      -> standard_review | detailed_review | escalated_review   (route by risk)
      -> persist              checks, risk assessment, escalation
    END

Mandatory controls are graph nodes, not tools: the LLM cannot skip them or
change their results. If the LLM is disabled or fails, the graph still
completes on the deterministic path with a rule-based briefing.
"""
import json
import logging
import re
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from agent import telemetry
from agent.graph.investigation_tools import applicable_tools, build_investigation_tools, related_invoice_ids
from agent.graph.prompts import FINAL_ANSWER_NUDGE, ORCHESTRATOR_SYSTEM_PROMPT
from agent.llm import TelemetryCallback, get_chat_model
from agent.policy_review import invoice_facts
from agent.tools.context import load_invoice_context
from agent.tools.risk import calculate_risk_score
from agent.tools.runner import (
    compliance_controls,
    mark_base_checks,
    run_policy_review,
    store_checks,
    store_risk,
    verification_controls,
)
from app.core.config import settings
from app.db.database import fetch_one_dict

logger = logging.getLogger(__name__)

MAX_BRIEFING_CHARS = 2000
# The briefing may recommend what to check, but never claim a decision
_DECISION_CLAIM = re.compile(r"\b(?:I|we)\s+(?:have\s+)?(?:approved|rejected|paid)\b|\bthis invoice (?:is|has been) (?:approved|rejected)\b", re.I)


class ReviewState(TypedDict, total=False):
    invoice_id: int
    base_checks: list
    checks: list
    risk: dict
    messages: Annotated[list, add_messages]
    llm_turns: int
    briefing: str
    briefing_source: str
    route: str
    escalation: dict
    agent_error: str


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
def rule_briefing(risk: dict) -> str:
    """Deterministic fallback briefing from the scored factors."""
    if not risk["factors"]:
        return "- All controls passed. Standard review: confirm the invoice matches the PDF."
    lines = [f"- {f['check_type'].replace('_', ' ').capitalize()} ({f['result']}): {f['reason']}"
             for f in risk["factors"][:5]]
    return "\n".join(lines)


_LEAKED_REASONING = re.compile(
    r"[{}]|`|\b(?:get_[a-z_]+|search_finance_policy|escalate_for_review|tool calls?|function call)\b"
    r"|\bI (?:will|would|am going to|have called|called|need to)\b|\bhere is (?:a|the) (?:brief )?briefing\b",
    re.I,
)
_CITATION = re.compile(r"\b[A-Z]{2,5}-POL\s+\d{1,2}(?:\.\d{1,2})*\b")


def supported_citations(checks: list[dict], investigations: list[dict]) -> set[str]:
    """Policy clauses the briefing may cite: those in findings or tool results."""
    text = " ".join(c.get("details") or "" for c in checks)
    text += " " + json.dumps([c.get("evidence") for c in checks], default=str)
    text += " " + " ".join(i.get("summary", "") for i in investigations)
    return set(_CITATION.findall(text))


def clean_briefing(text: str | None, allowed_citations: set[str] | None = None) -> str | None:
    """
    Keep the model's bullet points only, drop bullets that cite a policy
    clause nobody looked up, and reject briefings that claim a decision.
    """
    text = (text or "").strip()
    if not text or _DECISION_CLAIM.search(text):
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # Small models sometimes narrate their plan or print tool calls as text
    lines = [line for line in lines if not _LEAKED_REASONING.search(line)]
    bullets = [line for line in lines if line.startswith(("- ", "* ", "• "))]
    kept = bullets or lines
    if allowed_citations is not None:
        kept = [line for line in kept if set(_CITATION.findall(line)) <= allowed_citations]
    kept = ["- " + line.lstrip("-*• ").strip() for line in kept if len(line.lstrip("-*• ").strip()) > 3]
    briefing = "\n".join(kept)
    return briefing[:MAX_BRIEFING_CHARS] if len(briefing) >= 20 else None


def _tool_calls_used(messages: list) -> int:
    return sum(1 for m in messages if isinstance(m, ToolMessage))


def orchestrator_input(ctx: dict, checks: list[dict], risk: dict) -> str:
    rule_checks = [c for c in checks if c.get("source", "rule") == "rule"]
    payload = {
        "invoice": invoice_facts(ctx),
        "linked_po_number": (ctx.get("po") or {}).get("po_number"),
        "risk": {k: risk[k] for k in ("score", "level", "review_tier")},
        "findings": [
            {"check": c["check_type"], "result": c["result"], "details": c["details"][:300]}
            for c in rule_checks if c["result"] != "pass"
        ],
        "passed_checks": sorted({c["check_type"] for c in rule_checks if c["result"] == "pass"}),
        "related_invoice_ids": sorted(related_invoice_ids(checks)),
    }
    return json.dumps(payload, default=str)


# ------------------------------------------------------------------
# Graph
# ------------------------------------------------------------------
def build_review_graph(cursor, ctx: dict, record: dict, model=None):
    """Compiles the graph for one invoice. `model` is a LangChain chat model
    (None = orchestrator disabled)."""
    tools = build_investigation_tools(cursor, ctx, record.setdefault("checks_for_tools", []), record)
    max_calls = settings.AGENT_MAX_TOOL_CALLS

    def verification_agent(state: ReviewState):
        checks = mark_base_checks(list(state.get("base_checks", []))) + verification_controls(cursor, ctx)
        return {"checks": checks}

    def compliance_agent(state: ReviewState):
        checks = state["checks"] + compliance_controls(cursor, ctx)
        advisory = run_policy_review(cursor, ctx)  # optional, advisory only
        if advisory:
            checks.append(advisory)
        # The investigation tools may look up invoices the controls flagged
        record["checks_for_tools"][:] = checks
        return {"checks": checks}

    def risk_assessment(state: ReviewState):
        return {"risk": calculate_risk_score(state["checks"])}

    def orchestrator(state: ReviewState):
        if model is None:
            return {"agent_error": record.get("model_error") or "orchestrator disabled"}
        # Offer only the lookups that make sense now that the controls ran
        offered = applicable_tools(tools, ctx, state["checks"])
        offered_names = {t.name for t in offered}
        model_with_tools = model.bind_tools(offered)
        messages = list(state.get("messages", []))
        new = []
        if not messages:
            new = [SystemMessage(ORCHESTRATOR_SYSTEM_PROMPT),
                   HumanMessage(orchestrator_input(ctx, state["checks"], state["risk"]))]
        used = _tool_calls_used(messages)
        try:
            if used >= max_calls:
                new.append(HumanMessage(FINAL_ANSWER_NUDGE))
                response = model.invoke(messages + new)
                if getattr(response, "tool_calls", None):
                    # Budget spent: a final answer may not request more tools
                    response = AIMessage(content=response.content)
            else:
                response = model_with_tools.invoke(messages + new)
                calls = getattr(response, "tool_calls", None) or []
                # Only tools that were offered, and never more than the budget.
                # A fresh message (no reused id), so the reducer appends it.
                allowed = [c for c in calls if c.get("name") in offered_names][: max_calls - used]
                if len(allowed) != len(calls):
                    response = AIMessage(content=response.content, tool_calls=allowed)
        except Exception as e:  # LLM down / timeout / bad output: fall back to rules
            logger.warning("Orchestrator LLM failed: %s", e)
            return {"agent_error": f"{type(e).__name__}: {str(e)[:200]}"}
        return {"messages": new + [response], "llm_turns": state.get("llm_turns", 0) + 1}

    def after_orchestrator(state: ReviewState) -> str:
        if state.get("agent_error"):
            return "finalize"
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        if (isinstance(last, AIMessage) and last.tool_calls
                and _tool_calls_used(messages) + len(last.tool_calls) <= max_calls):
            return "tools"
        return "finalize"

    def finalize(state: ReviewState):
        risk = dict(state["risk"])
        last = state["messages"][-1] if state.get("messages") else None
        briefing = None
        if not state.get("agent_error") and isinstance(last, AIMessage) and not last.tool_calls:
            briefing = clean_briefing(
                last.content if isinstance(last.content, str) else str(last.content),
                supported_citations(state["checks"], record["investigations"]),
            )
        source = "ai" if briefing else "rule"
        briefing = briefing or rule_briefing(risk)

        escalation = None
        if risk["level"] == "high":
            escalation = {"raised_by": "rules", "reason": risk["summary"]}
        elif record["escalations"]:
            # The agent may raise the review level with a reason, never lower it
            risk["review_tier"] = "escalated"
            escalation = {"raised_by": "agent", "reason": record["escalations"][0]}
        return {"risk": risk, "briefing": briefing, "briefing_source": source, "escalation": escalation}

    def route_by_risk(state: ReviewState) -> str:
        return {"standard": "standard_review", "detailed": "detailed_review",
                "escalated": "escalated_review"}[state["risk"]["review_tier"]]

    def standard_review(state: ReviewState):
        return {"route": "standard"}

    def detailed_review(state: ReviewState):
        return {"route": "detailed"}

    def escalated_review(state: ReviewState):
        return {"route": "escalated"}

    def persist(state: ReviewState):
        risk = state["risk"]
        store_checks(cursor, ctx["invoice"]["invoice_id"], state["checks"])
        store_risk(cursor, ctx["invoice"]["invoice_id"], risk, briefing=state["briefing"],
                   briefing_source=state["briefing_source"], investigations=record["investigations"],
                   agent_run_id=telemetry.current_run_id())
        escalation = state.get("escalation")
        if escalation:
            cursor.execute(
                """
                INSERT INTO escalations (invoice_id, raised_by, reason)
                VALUES (%s, %s, %s)
                ON CONFLICT (invoice_id) WHERE status = 'open' DO NOTHING
                """,
                (ctx["invoice"]["invoice_id"], escalation["raised_by"], escalation["reason"][:2000]),
            )
        return {}

    graph = StateGraph(ReviewState)
    graph.add_node("verification_agent", verification_agent)
    graph.add_node("compliance_agent", compliance_agent)
    graph.add_node("risk_assessment", risk_assessment)
    graph.add_node("orchestrator", orchestrator)
    graph.add_node("tools", ToolNode(tools, handle_tool_errors=True))
    graph.add_node("finalize", finalize)
    graph.add_node("standard_review", standard_review)
    graph.add_node("detailed_review", detailed_review)
    graph.add_node("escalated_review", escalated_review)
    graph.add_node("persist", persist)

    graph.add_edge(START, "verification_agent")
    graph.add_edge("verification_agent", "compliance_agent")
    graph.add_edge("compliance_agent", "risk_assessment")
    graph.add_edge("risk_assessment", "orchestrator")
    graph.add_conditional_edges("orchestrator", after_orchestrator, {"tools": "tools", "finalize": "finalize"})
    graph.add_edge("tools", "orchestrator")
    graph.add_conditional_edges("finalize", route_by_risk,
                                ["standard_review", "detailed_review", "escalated_review"])
    for node in ("standard_review", "detailed_review", "escalated_review"):
        graph.add_edge(node, "persist")
    graph.add_edge("persist", END)
    return graph.compile()


def _orchestrator_model(record: dict):
    if not settings.AGENT_ORCHESTRATOR_ENABLED:
        record["model_error"] = "orchestrator disabled (AGENT_ORCHESTRATOR_ENABLED=false)"
        return None
    try:
        # Telemetry comes from the graph-level callback, not the model's own
        return get_chat_model(callbacks=[])
    except ValueError as e:
        record["model_error"] = str(e)
        return None


def run_invoice_review(cursor, invoice_id: int, base_checks: list[dict]) -> tuple[list[dict], dict]:
    """
    Run the review graph for a submitted invoice inside the caller's
    transaction. Returns (checks, risk) where risk also carries the
    briefing, investigations, route and escalation.
    """
    with telemetry.agent_run("review_graph", invoice_id=invoice_id) as run_id:
        ctx = load_invoice_context(cursor, invoice_id)
        record = {"investigations": [], "escalations": []}
        graph = build_review_graph(cursor, ctx, record, _orchestrator_model(record))
        state = graph.invoke(
            {"invoice_id": invoice_id, "base_checks": base_checks},
            config={"callbacks": [TelemetryCallback()], "recursion_limit": 40},
        )
    risk = dict(state["risk"])
    risk.update({
        "briefing": state["briefing"],
        "briefing_source": state["briefing_source"],
        "investigations": record["investigations"],
        "route": state["route"],
        "escalation": state.get("escalation"),
        "agent_note": state.get("agent_error"),
        "agent_run_id": run_id,
    })
    return state["checks"], risk


def invoice_agent_trace(cursor, invoice_id: int) -> dict | None:
    """Latest review run with its steps, for the approver's 'Agent trace'."""
    cursor.execute(
        """
        SELECT run_id, run_type, provider, model_name, status, started_at, duration_ms,
               llm_calls, tool_calls, prompt_tokens, completion_tokens, cost_usd, error_message
        FROM agent_runs
        WHERE invoice_id = %s AND run_type = 'review_graph'
        ORDER BY run_id DESC
        LIMIT 1
        """,
        (invoice_id,),
    )
    run = fetch_one_dict(cursor)
    if run is None:
        return None
    cursor.execute(
        """
        SELECT step_id, step_type, name, status, latency_ms, prompt_tokens, completion_tokens,
               error_message, metadata, created_at
        FROM agent_steps
        WHERE run_id = %s
        ORDER BY step_id
        """,
        (run["run_id"],),
    )
    columns = [d[0] for d in cursor.description]
    run["steps"] = [dict(zip(columns, row)) for row in cursor.fetchall()]
    return run


__all__ = ["run_invoice_review", "build_review_graph", "invoice_agent_trace", "rule_briefing"]
