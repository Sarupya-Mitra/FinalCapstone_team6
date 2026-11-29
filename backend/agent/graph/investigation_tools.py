"""
Read-only investigation tools the orchestrator LLM may call.

Each tool is built per review with the transaction's cursor and the invoice
context in a closure, and is deliberately scoped:
  * purchase orders / goods receipts of THIS invoice's vendor only
  * related invoices only if a control already flagged them
  * results are compact JSON with no bank details
Every call is recorded in `investigations` (stored with the risk assessment)
and as a telemetry tool step via the LangChain callbacks.
"""
import json

from langchain_core.tools import tool

from agent.rag.store import search_policy
from agent.tools.common import fmt, fmt_qty, normalize_number
from agent.tools.context import get_goods_received, get_purchase_order
from agent.tools.history import get_vendor_history

MAX_RESULT_CHARS = 1500


def _dump(data) -> str:
    text = json.dumps(data, default=str)
    return text if len(text) <= MAX_RESULT_CHARS else text[: MAX_RESULT_CHARS - 20] + '..." (truncated)'


def related_invoice_ids(checks: list[dict]) -> set[int]:
    """Invoices the controls themselves pointed at (duplicates etc.)."""
    ids = set()
    for check in checks:
        evidence = check.get("evidence") or {}
        for candidate in evidence.get("candidates", []) or []:
            if isinstance(candidate, dict) and isinstance(candidate.get("invoice_id"), int):
                ids.add(candidate["invoice_id"])
    return ids


def applicable_tools(tools: list, ctx: dict, checks: list[dict]) -> list:
    """
    Only offer lookups that can return something for THIS invoice: small
    models otherwise call them anyway, with invented ids or "null".
    """
    names = {"get_vendor_billing_history", "search_finance_policy", "escalate_for_review"}
    if ctx.get("po"):
        names |= {"get_purchase_order_details", "get_goods_received_notes"}
    if related_invoice_ids(checks):
        names.add("get_related_invoice")
    return [t for t in tools if t.name in names]


def build_investigation_tools(cursor, ctx: dict, checks: list[dict], record: dict):
    """
    record: {"investigations": [...], "escalations": [...]} collected while
    the graph runs.
    """
    vendor_id = ctx["invoice"]["vendor_id"]
    # `checks` is filled in place while the graph runs, so read it at call time

    def log(name: str, args: dict, result) -> str:
        text = _dump(result)
        record["investigations"].append({"tool": name, "args": args, "summary": text[:400]})
        return text

    def _vendor_po(po_number: str) -> dict | None:
        cursor.execute(
            """
            SELECT po_id FROM purchase_orders
            WHERE upper(regexp_replace(po_number, '[^A-Za-z0-9]', '', 'g')) = %s AND vendor_id = %s
            """,
            (normalize_number(po_number), vendor_id),
        )
        row = cursor.fetchone()
        return get_purchase_order(cursor, row[0]) if row else None

    @tool
    def get_purchase_order_details(po_number: str) -> str:
        """Lines of one of this vendor's purchase orders: item, ordered quantity, unit price, and received/accepted quantities."""
        po = _vendor_po(po_number)
        if po is None:
            return log("get_purchase_order_details", {"po_number": po_number},
                       {"error": f"No purchase order {po_number} for this vendor."})
        return log("get_purchase_order_details", {"po_number": po_number}, {
            "po_number": po["po_number"], "status": po["status"], "currency": po["currency"],
            "total": fmt(po["total_amount"]),
            "lines": [{"item": l["item_name"], "ordered": fmt_qty(l["quantity_ordered"]),
                       "unit_price": fmt(l["unit_price"]), "received": fmt_qty(l["quantity_received"]),
                       "rejected": fmt_qty(l["quantity_rejected"]), "accepted": fmt_qty(l["quantity_accepted"])}
                      for l in po["lines"]],
        })

    @tool
    def get_goods_received_notes(po_number: str) -> str:
        """Goods received notes (deliveries) recorded against one of this vendor's purchase orders."""
        po = _vendor_po(po_number)
        if po is None:
            return log("get_goods_received_notes", {"po_number": po_number},
                       {"error": f"No purchase order {po_number} for this vendor."})
        grns = get_goods_received(cursor, po["po_id"])
        return log("get_goods_received_notes", {"po_number": po_number}, {
            "po_number": po["po_number"],
            "receipts": [{"grn": g["grn_number"], "date": g["received_date"], "item": g["item_name"],
                          "received": fmt_qty(g["quantity_received"]), "rejected": fmt_qty(g["quantity_rejected"])}
                         for g in grns] or "No goods received yet.",
        })

    @tool
    def get_vendor_billing_history() -> str:
        """This vendor's recent invoices (number, date, total, status) and the last approved unit price per item."""
        history = get_vendor_history(cursor, vendor_id, ctx["invoice"]["invoice_id"])
        return log("get_vendor_billing_history", {}, {
            "recent_invoices": [{"number": i["invoice_number"], "date": i["invoice_date"],
                                 "total": fmt(i["total_amount"]), "status": i["status"]}
                                for i in history["invoices"][-8:]],
            "last_approved_prices": [{"item": p["item_name"], "unit_price": fmt(p["unit_price"]),
                                      "invoice": p["invoice_number"]} for p in history["last_prices"][:10]],
        })

    @tool
    def get_related_invoice(invoice_id: int) -> str:
        """Header and line items of another invoice that a control flagged as related (for example a possible duplicate)."""
        allowed_related = related_invoice_ids(checks)
        if invoice_id not in allowed_related:
            return log("get_related_invoice", {"invoice_id": invoice_id},
                       {"error": "Only invoices flagged by the controls can be looked up.",
                        "allowed": sorted(allowed_related)})
        cursor.execute(
            """
            SELECT invoice_number, invoice_date, total_amount, currency, status, created_at
            FROM invoices WHERE invoice_id = %s
            """,
            (invoice_id,),
        )
        row = cursor.fetchone()
        cursor.execute(
            "SELECT item_name, quantity, unit_price FROM invoice_items WHERE invoice_id = %s ORDER BY line_no",
            (invoice_id,),
        )
        items = cursor.fetchall()
        if not row:
            return log("get_related_invoice", {"invoice_id": invoice_id}, {"error": "Invoice not found."})
        number, inv_date, total, currency, status, created = row
        return log("get_related_invoice", {"invoice_id": invoice_id}, {
            "invoice_id": invoice_id, "number": number, "date": inv_date, "total": fmt(total),
            "currency": currency, "status": status, "submitted": created,
            "items": [{"item": n, "quantity": fmt_qty(q), "unit_price": fmt(p)} for n, q, p in items],
        })

    @tool
    def search_finance_policy(question: str) -> str:
        """Search the organisation's procurement and accounts-payable policies; returns the most relevant clauses with citations."""
        try:
            hits = search_policy(cursor, question[:300], k=3)
        except Exception as e:  # embeddings unavailable: tell the model, don't crash the review
            return log("search_finance_policy", {"question": question[:300]}, {"error": f"Policy search unavailable: {type(e).__name__}"})
        return log("search_finance_policy", {"question": question[:300]},
                   [{"citation": h["citation"], "text": h["content"][:400]} for h in hits])

    @tool
    def escalate_for_review(reason: str) -> str:
        """Route this invoice to escalated review (senior scrutiny). Only for serious problems; give a concrete reason. Cannot lower a review level."""
        reason = (reason or "").strip()[:500]
        if len(reason) < 15:
            return log("escalate_for_review", {"reason": reason}, {"error": "Give a concrete reason (at least 15 characters)."})
        record["escalations"].append(reason)
        return log("escalate_for_review", {"reason": reason}, {"status": "Escalation requested; the approver will see your reason."})

    return [
        get_purchase_order_details,
        get_goods_received_notes,
        get_vendor_billing_history,
        get_related_invoice,
        search_finance_policy,
        escalate_for_review,
    ]
