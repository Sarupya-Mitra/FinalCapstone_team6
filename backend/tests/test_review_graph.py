"""Tests for the LangGraph review graph (agent/graph) with a scripted fake LLM."""
from datetime import datetime

import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage

from agent.graph import review_graph as rg
from agent.graph.investigation_tools import build_investigation_tools
from app.routers import approvals
from app.schemas.approval import ApprovalDecisionSubmit
from tests.conftest import FakeConnection

CTX = {
    "invoice": {"invoice_id": 50, "vendor_id": 7, "invoice_number": "ABC/201-A", "currency": "INR",
                "total_amount": "3500.00", "tax_amount": "0", "invoice_date": "2026-11-13",
                "due_date": "2026-12-13", "po_id": 2},
    "vendor": {"vendor_name": "ABC Technologies", "verification_status": "verified", "payment_terms_days": 30},
    "items": [{"item_name": "Mouse", "quantity": 3, "unit_price": "500.00"}],
    "po": {"po_number": "PO-2026-0101"},
    "facts": {"tax_ids": ["ABC-TX-0101"]},
}

DUP_CHECK = {"check_type": "semantic_duplicate", "result": "fail", "source": "rule", "flags": [],
             "details": "Probable duplicate of invoice #36 (ABC-201).",
             "evidence": {"candidates": [{"invoice_id": 36}]}}
PO_WARN = {"check_type": "po_match", "result": "warning", "source": "rule", "flags": [],
           "details": "No purchase order is linked.", "evidence": {}}


class ScriptedModel:
    """Duck-typed chat model: returns the scripted messages in order."""

    def __init__(self, replies, fail=False):
        self.replies = list(replies)
        self.calls = []
        self.fail = fail

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        if self.fail:
            raise TimeoutError("model timed out")
        return self.replies.pop(0) if self.replies else AIMessage(content="- Nothing more to add here.")


def tool_call(name, args, i=1):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call_{i}"}])


@pytest.fixture
def graph_env(monkeypatch):
    """Stub the deterministic controls and storage; capture what is persisted."""
    stored = {}
    monkeypatch.setattr(rg, "verification_controls", lambda cursor, ctx: [dict(DUP_CHECK)])
    monkeypatch.setattr(rg, "compliance_controls", lambda cursor, ctx: [dict(PO_WARN)])
    monkeypatch.setattr(rg, "run_policy_review", lambda cursor, ctx: None)
    monkeypatch.setattr(rg, "store_checks", lambda cursor, invoice_id, checks: stored.update(checks=checks))
    monkeypatch.setattr(rg, "store_risk", lambda cursor, invoice_id, risk, **kw: stored.update(risk=risk, **kw))
    monkeypatch.setattr(rg.settings, "AGENT_MAX_TOOL_CALLS", 3)
    return stored


def run(model, conn=None, base=None, checks=None, monkeypatch=None):
    conn = conn or FakeConnection()
    record = {"investigations": [], "escalations": []}
    with conn.cursor() as cursor:
        graph = rg.build_review_graph(cursor, CTX, record, model)
        state = graph.invoke({"invoice_id": 50, "base_checks": base or []}, config={"recursion_limit": 40})
    return state, record, conn


# ---------------------------------------------------------------- deterministic path

def test_without_llm_the_graph_still_scores_routes_and_persists(graph_env):
    state, record, conn = run(model=None)
    assert [c["check_type"] for c in state["checks"]] == ["semantic_duplicate", "po_match"]
    assert state["risk"]["level"] == "medium" and state["route"] == "detailed"
    assert state["briefing_source"] == "rule"
    assert "Semantic duplicate (fail)" in state["briefing"]
    assert graph_env["briefing_source"] == "rule" and graph_env["investigations"] == []
    assert not any("INSERT INTO escalations" in sql for sql, _ in conn.executed)


def test_high_risk_is_escalated_by_the_rules(graph_env, monkeypatch):
    bank = {"check_type": "vendor_verification", "result": "fail", "source": "rule", "details": "Bank mismatch",
            "flags": ["bank_account_mismatch"], "evidence": {}}
    monkeypatch.setattr(rg, "verification_controls", lambda cursor, ctx: [bank])
    state, _, conn = run(model=None)
    assert state["route"] == "escalated"
    sql, params = next((s, p) for s, p in conn.executed if s.startswith("INSERT INTO escalations"))
    assert "ON CONFLICT (invoice_id) WHERE status = 'open' DO NOTHING" in sql
    assert params[:2] == (50, "rules")


# ---------------------------------------------------------------- orchestrator

def test_agent_investigates_flagged_invoice_and_writes_briefing(graph_env):
    related = FakeConnection(results=[
        ("ABC-201", "2026-11-11", "3500.00", "INR", "pending_approval", datetime(2026, 11, 12)),
        [("Mouse", 3, "500.00")],
    ])
    model = ScriptedModel([
        tool_call("get_related_invoice", {"invoice_id": 36}),
        AIMessage(content="Here is a briefing for the approver:\n"
                          "- Invoice #36 (ABC-201) bills the same 3 Mouse at 500.00 two days earlier.\n"
                          "- Confirm with ABC Technologies before paying both."),
    ])
    state, record, _ = run(model, conn=related)

    assert [i["tool"] for i in record["investigations"]] == ["get_related_invoice"]
    assert '"number": "ABC-201"' in record["investigations"][0]["summary"]
    assert state["briefing_source"] == "ai"
    assert state["briefing"].startswith("- Invoice #36 (ABC-201)")
    assert "Here is a briefing" not in state["briefing"]
    # the model received the findings, including which invoices it may look up
    assert '"related_invoice_ids": [36]' in model.calls[0][1].content


def test_related_invoice_lookup_is_limited_to_flagged_invoices(graph_env):
    conn = FakeConnection()
    model = ScriptedModel([tool_call("get_related_invoice", {"invoice_id": 999}),
                           AIMessage(content="- Duplicate of invoice #36 found by the controls; verify before paying.")])
    _, record, conn = run(model, conn=conn)
    assert "Only invoices flagged" in record["investigations"][0]["summary"]
    assert not any("FROM invoices WHERE invoice_id" in sql for sql, _ in conn.executed)


def test_only_applicable_tools_are_offered_and_run(graph_env, monkeypatch):
    # No flagged invoices and no linked PO: those lookups are not offered
    monkeypatch.setattr(rg, "verification_controls", lambda cursor, ctx: [dict(PO_WARN)])
    monkeypatch.setitem(CTX, "po", None)
    offered = []

    class Recording(ScriptedModel):
        def bind_tools(self, tools):
            offered.append(sorted(t.name for t in tools))
            return self

    model = Recording([
        AIMessage(content="", tool_calls=[
            {"name": "get_related_invoice", "args": {"invoice_id": 12338}, "id": "a"},
            {"name": "get_purchase_order_details", "args": {"po_number": "null"}, "id": "b"},
        ]),
        AIMessage(content="- No purchase order is linked; ask the requester for one."),
    ])
    conn = FakeConnection()
    _, record, conn = run(model, conn=conn)
    assert offered[0] == ["escalate_for_review", "get_vendor_billing_history", "search_finance_policy"]
    assert record["investigations"] == []  # invented calls were dropped, not executed
    assert conn.executed == []


def test_tool_budget_is_enforced(graph_env, monkeypatch):
    monkeypatch.setattr(rg.settings, "AGENT_MAX_TOOL_CALLS", 2)
    greedy = AIMessage(content="", tool_calls=[
        {"name": "escalate_for_review", "args": {"reason": f"Reason number {i} is long enough"}, "id": f"c{i}"}
        for i in range(5)
    ])
    model = ScriptedModel([greedy, greedy, AIMessage(content="- Two escalation reasons were recorded for review.")])
    state, record, _ = run(model)
    assert len(record["escalations"]) == 2  # 5 requested, budget 2
    assert "Do not call more tools" in model.calls[-1][-1].content  # final nudge sent


def test_agent_can_raise_but_not_lower_the_review_tier(graph_env):
    model = ScriptedModel([
        tool_call("escalate_for_review", {"reason": "Same items billed twice within two days by the same vendor"}),
        AIMessage(content="- Escalated: likely double billing of the same delivery."),
    ])
    state, _, conn = run(model)
    assert state["risk"]["level"] == "medium" and state["risk"]["review_tier"] == "escalated"
    assert state["route"] == "escalated"
    _, params = next((s, p) for s, p in conn.executed if s.startswith("INSERT INTO escalations"))
    assert params[1] == "agent" and "double" not in params[2] and "billed twice" in params[2]


def test_too_short_escalation_reason_is_refused(graph_env):
    model = ScriptedModel([tool_call("escalate_for_review", {"reason": "bad"}),
                           AIMessage(content="- Nothing escalated; review the duplicate finding.")])
    state, record, _ = run(model)
    assert record["escalations"] == [] and state["route"] == "detailed"


def test_llm_failure_falls_back_to_rule_briefing(graph_env):
    state, _, _ = run(ScriptedModel([], fail=True))
    assert state["briefing_source"] == "rule"
    assert "TimeoutError" in state["agent_error"]
    assert graph_env["briefing_source"] == "rule"


# ---------------------------------------------------------------- briefing guards

@pytest.mark.parametrize("text, allowed, expected", [
    ("- I have approved this invoice.", set(), None),
    ("- I will call the `get_related_invoice` tool.\n- {\"name\": \"x\"}", set(), None),
    ("Intro line\n- Price is 12.5% above the PO [AP-POL 3.2].\n- Ask for a credit note.", set(),
     "- Ask for a credit note."),
    ("- Price is 12.5% above the PO [AP-POL 3.2].\n- Ask for a credit note.", {"AP-POL 3.2"},
     "- Price is 12.5% above the PO [AP-POL 3.2].\n- Ask for a credit note."),
])
def test_clean_briefing(text, allowed, expected):
    assert rg.clean_briefing(text, allowed) == expected


def test_supported_citations_come_from_findings_and_tool_results():
    checks = [{"details": "PO required [AP-POL 3.1]", "evidence": {"clause": "VEN-POL 2.2 text"}}]
    investigations = [{"summary": '[{"citation": "PRC-POL 3.2"}]'}]
    assert rg.supported_citations(checks, investigations) == {"AP-POL 3.1", "VEN-POL 2.2", "PRC-POL 3.2"}


def test_vendor_po_lookup_is_scoped_to_the_invoice_vendor():
    conn = FakeConnection(results=[None])
    record = {"investigations": [], "escalations": []}
    with conn.cursor() as cursor:
        tools = {t.name: t for t in build_investigation_tools(cursor, CTX, [], record)}
        result = tools["get_purchase_order_details"].invoke({"po_number": "PO-2026-0103"})
    assert "No purchase order PO-2026-0103 for this vendor" in result
    assert conn.executed[0][1] == ("PO20260103", 7)


# ---------------------------------------------------------------- human approval of escalations

def _decide(fake_db, note, escalation=(9,)):
    conn = fake_db(
        "app.routers.approvals",
        results=[(50, "pending_approval", None), escalation,
                 (1, 50, 4, "approved", note, datetime(2026, 11, 29))],
    )
    result = approvals.decide_invoice(50, ApprovalDecisionSubmit(decision="approved", note=note),
                                      current_user={"id": 4, "role": "approver"})
    return result, conn


def test_escalated_invoice_needs_a_real_justification(fake_db):
    with pytest.raises(HTTPException) as exc:
        _decide(fake_db, "ok")
    assert exc.value.status_code == 422 and "escalated review" in exc.value.detail


def test_deciding_an_escalated_invoice_resolves_the_escalation(fake_db):
    note = "Called ABC: #36 was a draft sent in error; this is the only valid bill."
    _, conn = _decide(fake_db, note)
    sql, params = next((s, p) for s, p in conn.executed if s.startswith("UPDATE escalations"))
    assert params == (4, "approved", note, 9)
    assert conn.committed


def test_normal_invoice_keeps_short_notes(fake_db):
    _, conn = _decide(fake_db, "ok", escalation=None)
    assert not any(s.startswith("UPDATE escalations") for s, _ in conn.executed)


# ---------------------------------------------------------------- response schemas

def test_auditor_response_keeps_new_check_types_risk_and_escalation():
    """Regression: the auditor response model used to reject Phase 2 check
    types (500) and silently drop risk / escalation / evidence."""
    from app.schemas.auditor import AuditorInvoiceFullDetailsResponse

    now = datetime(2026, 11, 29)
    payload = {
        "invoice": {"invoice_id": 1, "vendor_id": 1, "currency": "INR", "original_filename": "a.pdf",
                    "file_size_bytes": 1, "status": "approved", "is_verified": True, "uploaded_by_clerk_id": 1,
                    "created_at": now, "updated_at": now, "risk_score": 60, "risk_level": "high",
                    "review_tier": "escalated", "po_number": "PO-1"},
        "items": [], "corrections": [], "extractions": [], "approvals": [],
        "checks": [{"check_id": 1, "invoice_id": 1, "check_type": t, "result": "pass", "checked_at": now,
                    "evidence": {"k": 1}, "source": "rule"}
                   for t in ("vendor_verification", "po_match", "three_way_match", "semantic_duplicate",
                             "anomaly", "authenticity", "policy")],
        "risk": {"score": 60, "briefing": "- x"},
        "risk_history": [{"score": 60}],
        "escalation": {"status": "resolved"},
    }
    out = AuditorInvoiceFullDetailsResponse.model_validate(payload).model_dump()
    assert out["risk"]["briefing"] == "- x" and out["escalation"]["status"] == "resolved"
    assert out["invoice"]["po_number"] == "PO-1" and out["checks"][0]["evidence"] == {"k": 1}
