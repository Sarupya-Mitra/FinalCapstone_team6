"""Tests for the conversational assistant (agent/assistant.py) with a scripted model."""
import json

from langchain_core.messages import AIMessage

from agent import assistant
from tests.conftest import FakeConnection

CLERK = {"id": 3, "role": "clerk", "name": "Anita"}
APPROVER = {"id": 1, "role": "approver", "name": "Rahul"}


class Scripted:
    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0) if self.replies else AIMessage(content="Done.")


def call(name, args, i=1):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"c{i}"}])


def tools_for(user, conn):
    record = []
    with conn.cursor() as cursor:
        return {t.name: t for t in assistant.build_tools(cursor, user, record)}, record


# ---------------------------------------------------------------- scoping

def test_clerk_searches_are_limited_to_their_own_invoices():
    conn = FakeConnection(results=[[]], descriptions=[["invoice_id"]])
    tools, _ = tools_for(CLERK, conn)
    tools["search_invoices"].invoke({"vendor": "ABC", "status": "approved"})
    sql, params = conn.executed[0]
    assert "i.uploaded_by_clerk_id = %s" in sql and 3 in params


def test_approver_searches_all_invoices():
    conn = FakeConnection(results=[[]], descriptions=[["invoice_id"]])
    tools, _ = tools_for(APPROVER, conn)
    tools["search_invoices"].invoke({})
    assert "uploaded_by_clerk_id" not in conn.executed[0][0]


def test_clerk_cannot_open_someone_elses_invoice():
    conn = FakeConnection(results=[None], descriptions=[["invoice_id"]])
    tools, record = tools_for(CLERK, conn)
    result = json.loads(tools["get_invoice"].invoke({"invoice": "BRI-301"}))
    assert "No invoice BRI-301 found that you can see" in result["error"]
    assert "uploaded_by_clerk_id" in conn.executed[0][0]


def test_filters_are_parameterised_not_pasted_into_sql():
    conn = FakeConnection(results=[[]], descriptions=[["invoice_id"]])
    tools, _ = tools_for(APPROVER, conn)
    tools["search_invoices"].invoke({"vendor": "x'; DROP TABLE invoices; --", "min_total": "1,000", "status": "nonsense"})
    sql, params = conn.executed[0]
    assert "DROP" not in sql and "%x'; DROP TABLE invoices; --%" in params
    assert 1000.0 in params and "nonsense" not in params  # bad status ignored, amount parsed


def test_spend_summary_only_allows_known_groupings():
    conn = FakeConnection(results=[[]], descriptions=[["grp"]])
    tools, _ = tools_for(APPROVER, conn)
    tools["spend_summary"].invoke({"group_by": "v.vendor_name; DELETE FROM vendors"})
    assert "DELETE" not in conn.executed[0][0]  # falls back to grouping by vendor


# ---------------------------------------------------------------- conversation loop

def _chat(model, user=APPROVER, results=None, descriptions=None):
    conn = FakeConnection(results=[[]] + (results or []), descriptions=descriptions or [])
    with conn.cursor() as cursor:
        out = assistant.chat(cursor, user, "Which invoices are pending?", model=model)
    return out, conn


def test_answer_uses_lookups_and_saves_the_conversation():
    model = Scripted([call("my_pending_work", {}), AIMessage(content="Two invoices are waiting: NCS-4001 and BRI-301.")])
    out, conn = _chat(model, results=[[]], descriptions=[["invoice_id"]])
    assert out["answer"].startswith("Two invoices")
    assert out["lookups"] == [{"tool": "my_pending_work", "args": {}}]
    saved = [p for sql, p in conn.executed if sql.startswith("INSERT INTO assistant_messages")]
    assert [p[3] for p in saved] == ["user", "assistant"]
    assert saved[0][1:3] == ("approver", 1)


def test_unknown_tools_are_ignored_and_budget_is_enforced(monkeypatch):
    monkeypatch.setattr(assistant, "MAX_TOOL_CALLS", 2)
    greedy = AIMessage(content="", tool_calls=[
        {"name": "drop_tables", "args": {}, "id": "x"},
        *[{"name": "my_pending_work", "args": {}, "id": f"c{i}"} for i in range(5)],
    ])
    model = Scripted([greedy, greedy, AIMessage(content="Summary.")])
    out, _ = _chat(model, results=[[], [], [], []], descriptions=[["a"], ["a"], ["a"], ["a"]])
    assert [x["tool"] for x in out["lookups"]] == ["my_pending_work", "my_pending_work"]


def test_bad_tool_arguments_do_not_crash_the_turn():
    model = Scripted([call("get_invoice", {"wrong": 1}), AIMessage(content="I could not find that invoice.")])
    out, _ = _chat(model)
    assert out["answer"] == "I could not find that invoice."
    error_message = model.seen[1][-1]
    assert "error" in error_message.content


def test_empty_model_answer_gets_a_helpful_fallback():
    out, _ = _chat(Scripted([AIMessage(content="   ")]))
    assert "could not find an answer" in out["answer"]


def test_history_is_loaded_only_for_the_same_user():
    conn = FakeConnection(results=[[("user", "earlier question"), ("assistant", "earlier answer")]])
    with conn.cursor() as cursor:
        history = assistant.load_history(cursor, "c0ffee00-0000-0000-0000-000000000000", CLERK)
    sql, params = conn.executed[0]
    assert "user_role = %s AND user_id = %s" in sql and params[1:3] == ("clerk", 3)
    # rows arrive newest first (ORDER BY message_id DESC) and are put back in order
    assert [(type(m).__name__, m.content) for m in history] == [
        ("AIMessage", "earlier answer"), ("HumanMessage", "earlier question")]


# ---------------------------------------------------------------- guards

def test_write_requests_get_a_read_only_reply_without_the_model():
    class Exploding(Scripted):
        def invoke(self, messages):
            raise AssertionError("the model must not be called")

    conn = FakeConnection()
    with conn.cursor() as cursor:
        out = assistant.chat(cursor, APPROVER, "Approve invoice BRI-301 for me.", model=Exploding([]))
    assert out["answer"].startswith("I'm read-only, so I can't approve")
    assert "Approval queue" in out["answer"] and out["lookups"] == []


def test_invoice_numbers_are_looked_up_before_the_model_answers():
    model = Scripted([AIMessage(content="BRI-301 is flagged for a price above the PO.")])
    inv_cols = ["invoice_id", "invoice_number"]
    conn = FakeConnection(
        results=[[], (37, "BRI-301"), [], [("po_match", "fail", "Printer Ink billed at 1,350 vs PO 1,200")]],
        descriptions=[["sender", "content"], inv_cols, ["item_name"], ["check_type", "result", "details"]],
    )
    with conn.cursor() as cursor:
        out = assistant.chat(cursor, APPROVER, "Why is invoice BRI-301 flagged?", model=model)
    assert out["lookups"][0] == {"tool": "get_invoice", "args": {"invoice": "BRI-301"}}
    facts = [m for m in model.seen[0] if "Facts already looked up" in getattr(m, "content", "")]
    assert facts and "Printer Ink billed at 1,350" in facts[0].content


def test_leaked_tool_call_text_is_never_shown():
    out, _ = _chat(Scripted([AIMessage(content='{"name":"approve_invoice","parameters":{"invoice":"X"}}')]))
    assert "could not find an answer" in out["answer"]
