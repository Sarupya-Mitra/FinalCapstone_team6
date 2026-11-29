"""Tests for policy RAG (chunking, retrieval), policy rules and the advisory review."""
from datetime import date
from decimal import Decimal as D

import numpy as np
import pytest
from fastapi import HTTPException

from agent import policy_review
from agent.rag import store
from agent.rag.chunking import chunk_policy, embedding_text
from agent.tools.policy import check_policy_rules, evaluate_rule
from app.routers import policies as policies_router
from app.schemas.policy import PARAM_VALIDATORS, PolicyRuleUpdate
from tests.conftest import FakeConnection

TODAY = date(2026, 11, 29)

POLICY = """# Accounts Payable Policy

Intro text without a clause number that is long enough to stand on its own as a chunk of text.

## 3. Purchase orders

3.1 A purchase order is required above INR 10,000.

3.2 Unit prices may exceed the PO by 2%.
Continuation line of clause 3.2.

## 4. Payment

4.1 Pay only the registered bank account.
"""


# ---------------------------------------------------------------- chunking

def test_chunks_follow_numbered_clauses_with_headings():
    chunks = chunk_policy(POLICY)
    assert [c.clause_ref for c in chunks] == [None, "3.1", "3.2", "4.1"]
    assert chunks[2].heading == "3. Purchase orders"
    assert "Continuation line" in chunks[2].content
    assert embedding_text(chunks[1], "AP Policy").startswith("AP Policy\n3. Purchase orders\n3.1")


def test_long_clause_is_split_below_the_limit():
    text = "5.1 " + ("word " * 600)
    chunks = chunk_policy(text)
    assert len(chunks) > 1
    assert all(len(c.content) <= 1200 for c in chunks)
    assert all(c.clause_ref == "5.1" for c in chunks)


def test_empty_document_has_no_chunks():
    assert chunk_policy("   \n\n ") == []


# ---------------------------------------------------------------- retrieval

ROWS = [
    # chunk_id, clause_ref, heading, content, embedding, document_id, code, title, version
    (1, "3.1", "3. Purchase orders", "A purchase order is required above INR 10,000.", [1.0, 0.0, 0.0], 1, "AP-POL", "AP", "2.1"),
    (2, "3.2", "3. Purchase orders", "Catering is limited to INR 500 per person.", [0.0, 1.0, 0.0], 1, "AP-POL", "AP", "2.1"),
    (3, "4.1", "4. Payment", "Pay only the registered bank account.", [0.6, 0.0, 0.8], 1, "AP-POL", "AP", "2.1"),
]


@pytest.fixture
def index(monkeypatch):
    store.invalidate_cache()
    monkeypatch.setattr(store, "model_id", lambda: "fake:model")

    def connect():
        return FakeConnection(results=[(3, 3, "2026-11-29"), ROWS])

    return connect


def _search(conn, monkeypatch, query_vector, query="question", k=2):
    monkeypatch.setattr(store, "embed_texts", lambda texts, purpose="": np.array([query_vector], dtype=np.float32))
    with conn.cursor() as cursor:
        return store.search_policy(cursor, query, k=k)


def test_search_ranks_by_similarity_and_cites_clauses(index, monkeypatch):
    hits = _search(index(), monkeypatch, [0.0, 1.0, 0.0])
    assert [h["citation"] for h in hits] == ["AP-POL 3.2", "AP-POL 3.1"]
    assert hits[0]["semantic"] == 1.0


def test_keyword_overlap_breaks_semantic_ties(index, monkeypatch):
    # equal semantic score for 3.1 and 4.1; "bank account" words favour 4.1
    v = np.array([0.6, 0.0, 0.8]) + np.array([1.0, 0.0, 0.0])
    v = v / np.linalg.norm(v)
    hits = _search(index(), monkeypatch, v.tolist(), query="registered bank account")
    assert hits[0]["citation"] == "AP-POL 4.1"


def test_search_uses_cache_until_chunks_change(index, monkeypatch):
    _search(index(), monkeypatch, [1.0, 0.0, 0.0])
    # Same cache key: only the key query runs, the vectors are not reloaded
    conn = FakeConnection(results=[(3, 3, "2026-11-29")])
    hits = _search(conn, monkeypatch, [1.0, 0.0, 0.0])
    assert hits[0]["citation"] == "AP-POL 3.1"
    assert len(conn.executed) == 1


def test_dimension_mismatch_asks_for_reindex(index, monkeypatch):
    with pytest.raises(ValueError, match="re-index"):
        _search(index(), monkeypatch, [1.0, 0.0])


def test_empty_query_or_index(index, monkeypatch):
    with index().cursor() as cursor:
        assert store.search_policy(cursor, "  ") == []
    store.invalidate_cache()
    empty = FakeConnection(results=[(0, 0, ""), []])
    assert _search(empty, monkeypatch, [1.0, 0.0, 0.0]) == []


# ---------------------------------------------------------------- policy rules

def _ctx(**invoice):
    inv = {"currency": "INR", "total_amount": D("14160.00"), "tax_amount": D("2160.00"), "po_id": None,
           "invoice_date": date(2026, 11, 18), "due_date": date(2026, 12, 18)}
    inv.update(invoice)
    return {"invoice": inv, "vendor": {"verification_status": "verified", "payment_terms_days": 30},
            "items": [], "facts": {}}


def _rule(key, params, severity="fail"):
    return {"rule_key": key, "params": params, "severity": severity, "document_id": 1, "clause_ref": "3.1"}


@pytest.mark.parametrize("rule, ctx, breached", [
    (_rule("po_required_above", {"amounts": {"INR": 10000}}), _ctx(), True),
    (_rule("po_required_above", {"amounts": {"INR": 10000}}), _ctx(po_id=7), False),
    (_rule("po_required_above", {"amounts": {"INR": 10000}}), _ctx(total_amount=D("9000")), False),
    (_rule("po_required_above", {"amounts": {"INR": 10000}}), _ctx(currency="USD"), False),  # no USD limit set
    (_rule("max_invoice_age_days", {"days": 90}), _ctx(invoice_date=date(2026, 7, 1)), True),
    (_rule("allowed_currencies", {"currencies": ["INR", "USD"]}), _ctx(currency="GBP"), True),
    (_rule("payment_terms_match", {"tolerance_days": 0}), _ctx(due_date=date(2026, 11, 25)), True),
    (_rule("payment_terms_match", {"tolerance_days": 0}), _ctx(), False),
    (_rule("tax_required_above", {"amounts": {"INR": 5000}}), _ctx(tax_amount=D("0")), True),
])
def test_evaluate_rule(rule, ctx, breached):
    assert (evaluate_rule(rule, ctx, TODAY) is not None) == breached


def test_unverified_vendor_limit():
    rule = _rule("unverified_vendor_limit", {"amounts": {"INR": 25000}})
    ctx = _ctx(total_amount=D("30000"))
    assert evaluate_rule(rule, ctx, TODAY) is None
    ctx["vendor"]["verification_status"] = "unverified"
    assert evaluate_rule(rule, ctx, TODAY) is not None


def test_policy_check_cites_the_clause_text():
    rule_cols = ["rule_key", "description", "params", "severity", "document_id", "clause_ref"]
    conn = FakeConnection(
        results=[
            [("po_required_above", "PO needed", {"amounts": {"INR": 10000}}, "fail", 1, "3.1")],
            ("AP-POL", "AP Policy", "2.1", "3.1", "A purchase order is required above INR 10,000."),
        ],
        descriptions=[rule_cols],
    )
    with conn.cursor() as cursor:
        check = check_policy_rules(cursor, _ctx(), today=TODAY)
    assert check.result == "fail"
    assert check.details.endswith("[AP-POL 3.1]")
    assert check.evidence["breaches"][0]["clause"].startswith("A purchase order is required")


# ---------------------------------------------------------------- rule params validation

@pytest.mark.parametrize("key, params", [
    ("po_required_above", {"amounts": {"INR": -1}}),
    ("po_required_above", {"amounts": {"RUPEES": 10}}),
    ("max_invoice_age_days", {"days": 0}),
    ("max_invoice_age_days", {"days": True}),
    ("allowed_currencies", {"currencies": []}),
    ("payment_terms_match", {"tolerance_days": "3"}),
])
def test_bad_rule_params_are_rejected(key, params):
    with pytest.raises(ValueError):
        PARAM_VALIDATORS[key](params)


def test_update_rule_rejects_bad_params_before_touching_the_db(fake_db):
    conn = fake_db("app.routers.policies")
    with pytest.raises(HTTPException) as exc:
        policies_router.update_rule(
            "max_invoice_age_days", PolicyRuleUpdate(params={"days": -5}), current_user={"role": "auditor"}
        )
    assert exc.value.status_code == 422
    assert conn.executed == []


def test_update_unknown_rule_is_404():
    with pytest.raises(HTTPException) as exc:
        policies_router.update_rule("no_such_rule", PolicyRuleUpdate(active=False), current_user={})
    assert exc.value.status_code == 404


# ---------------------------------------------------------------- advisory review

FACTS = {"total_amount": "21,000.00", "vendor_is_verified": True, "purchase_order_linked": True,
         "supplier_tax_id_shown_on_invoice": True,
         "items": [{"item": "Lunch", "quantity": "50", "unit_price": "400.00"}]}


@pytest.mark.parametrize("details, contradicts", [
    ("The total is above INR 25,000", True),                          # 21,000 is not above 25,000
    ("The invoice total exceeds the limit of INR 10,000", False),      # true statement
    ("Costs exceed INR 500 per person per meal", True),                # unit price 400 <= 500
    ("The vendor has not been verified", True),
    ("No purchase order is linked", True),
    ("The invoice does not show the supplier's GSTIN", True),
    ("Lunch is a catering cost", False),
])
def test_fact_guard(details, contradicts):
    assert policy_review.contradicts_facts(details, FACTS) is contradicts


def _clause(citation, heading="3. Purchase orders"):
    return {"chunk_id": hash(citation), "citation": citation, "content": f"text of {citation}",
            "score": 0.7, "heading": heading}


def test_review_keeps_only_cited_supported_findings(monkeypatch):
    monkeypatch.setattr(policy_review, "search_policy",
                        lambda cursor, q, k=5, min_score=0: [_clause("AP-POL 3.1"), _clause("AP-POL 4.1", "4. Approval")])
    monkeypatch.setattr(policy_review, "chat_completion", lambda *a, **kw: """{"findings": [
        {"citation": "AP-POL 3.1", "result": "fail", "details": "Total above INR 10,000 needs a PO and none is linked"},
        {"citation": "XX-POL 9.9", "result": "fail", "details": "Invented clause"},
        {"citation": "AP-POL 3.1", "result": "warning", "details": "The vendor has not been verified"}
    ]}""")
    ctx = _ctx(total_amount=D("14160.00"))
    ctx["vendor"]["vendor_name"] = "Bright"
    check = policy_review.review_against_policy(None, ctx)

    assert check.result == "warning"  # model "fail" downgraded: advisory only
    assert check.details.startswith("[AI advisory]") and "[AP-POL 3.1]" in check.details
    assert [f["citation"] for f in check.evidence["findings"]] == ["AP-POL 3.1"]
    assert check.evidence["dropped_contradicting_facts"] == 1
    # approval-process clauses are never sent to the model
    assert [c["citation"] for c in check.evidence["clauses"]] == ["AP-POL 3.1"]


def test_review_returns_none_without_relevant_clauses(monkeypatch):
    monkeypatch.setattr(policy_review, "search_policy", lambda *a, **kw: [])
    assert policy_review.review_against_policy(None, _ctx()) is None


def test_runner_skips_review_when_disabled(monkeypatch):
    from agent.tools import runner

    monkeypatch.setattr(runner.settings, "AI_POLICY_REVIEW_ENABLED", False)
    assert runner.run_policy_review(None, _ctx()) is None
