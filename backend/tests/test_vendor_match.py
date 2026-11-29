"""Vendor matching for bulk upload: deterministic decisions, drafts and the vendor agent."""
import pytest
from langchain_core.messages import AIMessage

from agent.vendor_match import agent_graph, lookups, resolver
from agent.vendor_match.lookups import Candidate, company_key, name_similarity
from app.core.config import settings


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch):
    monkeypatch.setattr(settings, "AI_TELEMETRY_ENABLED", False)
    monkeypatch.setattr(settings, "VENDOR_AGENT_ENABLED", True)


def cand(vendor_id, vendor_name, **signals):
    c = Candidate(vendor_id, vendor_name)
    for signal, weight in signals.items():
        c.add(signal, weight, f"{signal} matches")
    return c


def facts(**overrides):
    base = {"names": [], "header_names": [], "address": None, "phones": [], "website": None,
            "emails": [], "email_domains": [], "tax_ids": [], "po_numbers": [], "bank_accounts": []}
    return {**base, **overrides}


def use_pool(monkeypatch, *candidates):
    monkeypatch.setattr(resolver, "deterministic_candidates",
                        lambda cursor, f: {c.vendor_id: c for c in candidates})


# ---------------------------------------------------------------- names

@pytest.mark.parametrize("a, b, expected_min", [
    ("ACME Supplies Pvt. Ltd.", "Acme Supplies", 1.0),
    ("Nimbus", "Nimbus Cloud Services", 0.85),
    ("Bright Office Supplies", "Bright Office Supply", 0.9),
])
def test_company_names_are_compared_without_legal_suffixes(a, b, expected_min):
    assert name_similarity(a, b) >= expected_min


def test_unrelated_names_do_not_match():
    assert name_similarity("Metro Logistics", "Greenleaf Catering") < lookups.NAME_MIN_SIMILARITY
    assert company_key("The Pvt Ltd") == ""


def test_scores_combine_independent_evidence():
    c = cand(1, "A", tax_id=0.9, email_domain=0.6)
    assert c.score == pytest.approx(1 - 0.1 * 0.4)
    assert c.strong == {"tax_id"}


# ---------------------------------------------------------------- deterministic decision

def test_single_vendor_with_a_strong_identifier_is_assigned_without_the_llm(monkeypatch):
    use_pool(monkeypatch, cand(7, "Nimbus", tax_id=0.9, email_domain=0.6), cand(8, "Nimbo", name=0.5))
    monkeypatch.setattr(agent_graph, "run_vendor_agent",
                        lambda *a, **k: pytest.fail("the agent must not run"))

    result = resolver.resolve_vendor(None, facts(tax_ids=["NCS-TX-2002"]))

    assert result["status"] == "ready" and result["vendor_id"] == 7
    assert result["method"] == "deterministic"
    assert [c["vendor_id"] for c in result["candidates"]] == [8]   # other possible owner


def test_conflicting_identifiers_are_not_auto_assigned(monkeypatch):
    use_pool(monkeypatch, cand(1, "Metro", tax_id=0.9, bank_account=0.9), cand(2, "ABC", po_number=0.8))
    monkeypatch.setattr(settings, "VENDOR_AGENT_ENABLED", False)

    result = resolver.resolve_vendor(None, facts(tax_ids=["X"]))

    assert result["status"] == "needs_vendor"
    assert "different vendors" in result["warnings"][0]
    assert {c["vendor_id"] for c in result["candidates"]} == {1, 2}
    assert result["draft"] is None          # the vendor exists: pick it, don't create one


def test_clear_name_leader_is_used_when_the_agent_is_off(monkeypatch):
    use_pool(monkeypatch, cand(3, "Bright Office Supplies", name=0.7))
    monkeypatch.setattr(settings, "VENDOR_AGENT_ENABLED", False)

    result = resolver.resolve_vendor(None, facts(names=["Bright Office Supply"]))

    assert result["vendor_id"] == 3 and result["method"] == "fuzzy"


def test_unknown_vendor_gets_a_prefilled_draft(monkeypatch):
    use_pool(monkeypatch)
    monkeypatch.setattr(settings, "VENDOR_AGENT_ENABLED", False)
    found = facts(names=["Zenith Stationers Pvt Ltd"], address="14 Park Street, Kolkata",
                  emails=["accounts@zenith.example"], email_domains=["zenith.example"],
                  phones=["+91-33-5550-1234"], tax_ids=["19ZENIT1234Q1Z9"], bank_accounts=["123456789012"])

    result = resolver.resolve_vendor(None, found, {"invoice_date": "2026-11-01", "due_date": "2026-11-16"})

    draft = result["draft"]
    assert result["status"] == "needs_vendor"
    assert draft["vendor_name"] == "Zenith Stationers Pvt Ltd"
    assert draft["tax_id"] == "19ZENIT1234Q1Z9"
    assert draft["email_domain"] == "zenith.example"
    assert draft["contact_reference"] == "accounts@zenith.example"
    assert draft["payment_terms_days"] == 15
    assert draft["bank_account_number"] == "123456789012"
    assert draft["missing_fields"] == []
    assert result["group_key"] == "tax:19ZENIT1234Q1Z9"


def test_draft_lists_what_the_clerk_must_still_fill_in():
    draft = resolver.draft_vendor(facts(names=["Solo Traders"]), None)
    assert draft["missing_fields"] == ["contact_reference", "tax_id"]


def test_free_mail_domain_is_not_used_as_the_vendor_domain():
    draft = resolver.draft_vendor(facts(names=["X"], emails=["x@gmail.com"], email_domains=["gmail.com"]), None)
    assert draft["email_domain"] is None and draft["contact_reference"] == "x@gmail.com"


def test_public_facts_mask_bank_accounts():
    shown = resolver.public_facts(facts(bank_accounts=["123456789012"]))
    assert shown["bank_accounts"] == ["••••9012"]


# ---------------------------------------------------------------- agent decision parsing

def test_agent_cannot_pick_a_vendor_no_lookup_returned():
    pool = {1: cand(1, "A", name=0.6)}
    decision = agent_graph.parse_decision('{"decision": "match", "vendor_id": 99, "confidence": 0.9}', pool)
    assert decision["decision"] == "unsure" and decision["vendor_id"] is None


def test_agent_confidence_is_capped_without_a_strong_identifier():
    pool = {1: cand(1, "A", name=0.6)}
    decision = agent_graph.parse_decision(
        '```json\n{"decision": "match", "vendor_id": 1, "confidence": 0.99, "reason": "same name"}\n```', pool)
    assert decision["vendor_id"] == 1 and decision["confidence"] == agent_graph.NAME_ONLY_MAX_CONFIDENCE


@pytest.mark.parametrize("content", ["not json", '{"decision": "approve"}', "[]"])
def test_unusable_agent_answers_are_ignored(content):
    assert agent_graph.parse_decision(content, {}) is None


# ---------------------------------------------------------------- the agent graph

class ScriptedModel:
    def __init__(self, replies, fail=False):
        self.replies, self.fail, self.calls = list(replies), fail, []

    def bind_tools(self, tools):
        self.offered = [t.name for t in tools]
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        if self.fail:
            raise TimeoutError("model timed out")
        return self.replies.pop(0)


def tool_call(name, args, i=1):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call_{i}"}])


def test_agent_chooses_a_tool_and_matches_the_vendor_it_found(monkeypatch):
    def fake_by_name(cursor, names, address=None, pool=None, min_similarity=0.6):
        assert names == ["Bright"]
        return {5: cand(5, "Bright Office Supplies", name=0.6)}

    monkeypatch.setattr(lookups, "by_name", fake_by_name)
    model = ScriptedModel([
        tool_call("search_vendors_by_name", {"name": "Bright"}),
        AIMessage(content='{"decision": "match", "vendor_id": 5, "confidence": 0.7, '
                          '"reason": "Only vendor named Bright"}'),
    ])
    pool = {}

    result = agent_graph.run_vendor_agent(None, facts(names=["Bright Ofice Supplies"]), None, pool, model=model)

    assert result["decision"]["vendor_id"] == 5
    assert result["trace"] == [{"tool": "search_vendors_by_name", "args": {"name": "Bright"}, "results": 1}]
    assert 5 in pool                              # the tool's hit joined the candidate pool
    assert "check_bank_account_on_document" in model.offered


def test_bank_numbers_never_reach_the_model(monkeypatch):
    monkeypatch.setattr(lookups, "by_bank_accounts", lambda cursor, accounts, pool=None: {})
    model = ScriptedModel([
        tool_call("check_bank_account_on_document", {}),
        AIMessage(content='{"decision": "new_vendor", "vendor_id": null, "confidence": 0.8, "reason": "x"}'),
    ])
    agent_graph.run_vendor_agent(None, facts(names=["X"], bank_accounts=["998877665544"]), None, {}, model=model)

    sent = " ".join(str(m.content) for call in model.calls for m in call)
    assert "998877665544" not in sent and "5544" not in sent


def test_tool_budget_is_enforced(monkeypatch):
    monkeypatch.setattr(settings, "VENDOR_AGENT_MAX_TOOL_CALLS", 1)
    monkeypatch.setattr(lookups, "by_tax_id", lambda cursor, ids, pool=None: {})
    two_calls = AIMessage(content="", tool_calls=[
        {"name": "lookup_vendor_by_tax_id", "args": {"tax_id": "A"}, "id": "call_1"},
        {"name": "lookup_vendor_by_tax_id", "args": {"tax_id": "B"}, "id": "call_2"},  # over budget
    ])
    model = ScriptedModel([
        two_calls,
        AIMessage(content='{"decision": "unsure", "vendor_id": null, "confidence": 0.2, "reason": "?"}'),
    ])
    result = agent_graph.run_vendor_agent(None, facts(tax_ids=["A"]), None, {}, model=model)
    assert [t["args"] for t in result["trace"]] == [{"tax_id": "A"}]
    assert result["decision"]["decision"] == "unsure"
    assert agent_graph.FINAL_NUDGE in str(model.calls[-1][-1].content)


def test_llm_failure_falls_back_to_the_deterministic_ranking(monkeypatch):
    use_pool(monkeypatch, cand(3, "Bright Office Supplies", name=0.7))
    monkeypatch.setattr(agent_graph, "get_chat_model", lambda **k: ScriptedModel([], fail=True))

    result = resolver.resolve_vendor(None, facts(names=["Bright Office Supply"]))

    assert result["agent"]["error"].startswith("TimeoutError")
    assert result["vendor_id"] == 3 and result["method"] == "fuzzy"


def test_agent_new_vendor_decision_keeps_the_draft(monkeypatch):
    use_pool(monkeypatch)
    monkeypatch.setattr(agent_graph, "get_chat_model", lambda **k: ScriptedModel([
        AIMessage(content='{"decision": "new_vendor", "vendor_id": null, "confidence": 0.9, '
                          '"reason": "No vendor with this name or tax id"}'),
    ]))
    result = resolver.resolve_vendor(None, facts(names=["Zenith"], tax_ids=["Z1"]))
    assert result["status"] == "needs_vendor" and result["draft"]["vendor_name"] == "Zenith"
    assert "AI agent: No vendor" in result["warnings"][0]
