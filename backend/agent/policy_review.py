"""
RAG-based policy review (advisory).

1. Build a few retrieval questions from the invoice's facts.
2. search_policy() returns the most relevant clauses (with citations).
3. The LLM checks the invoice against ONLY those clauses and must cite them.

The output is an advisory 'policy' check (source = 'ai'): a model "fail"
is stored as a warning, citations outside the retrieved set are dropped,
and it never adds risk points. The binding policy rules are evaluated
deterministically by agent/tools/policy.py.
"""
import json
import re
from decimal import Decimal, InvalidOperation

from agent.client import AIAgentError, chat_completion, parse_json_response
from agent.prompts import POLICY_REVIEW_SYSTEM_PROMPT
from agent.rag.store import search_policy
from agent.tools.common import Check, RESULT_ORDER, dec, fmt

MAX_CLAUSES = 6
PER_QUERY = 2
CLAUSE_MIN_SCORE = 0.35

_EXCEEDS = re.compile(
    r"\b(?:exceed(?:s|ing)?|above|over|more than)\s+(?:the\s+(?:limit|threshold|maximum)\s+of\s+)?"
    r"(?:INR|USD|EUR|Rs\.?|₹)?\s*([\d,]+(?:\.\d+)?)",
    re.I,
)
_NOT_VERIFIED = re.compile(r"\b(?:not (?:been )?verified|unverified|verification (?:is )?(?:not|in)complete|verification not completed)\b", re.I)
_PER_UNIT = re.compile(r"\bper\s+(?:person|head|meal|plate|unit|item|piece)\b", re.I)
_NO_TAX_ID = re.compile(r"\b(?:does not|doesn't|not|no|missing|without)\b[^.]{0,60}\b(?:tax registration|GSTIN|tax id)\b", re.I)
# Policy sections about workflow, not about the invoice itself: the invoice
# cannot comply or breach them at submission, so they are never reviewed.
_PROCESS_SECTION = re.compile(r"\b(?:approval|onboarding|suspension|performance|purpose|scope|general principles)\b", re.I)
_NO_PO = re.compile(r"\b(?:no|without|missing)\s+(?:a\s+)?(?:purchase order|PO)\b|\bnot linked to a (?:purchase order|PO)\b", re.I)


def invoice_facts(ctx: dict) -> dict:
    """What the model may see: no bank details, no document text."""
    inv, vendor = ctx["invoice"], ctx["vendor"] or {}
    return {
        "vendor": vendor.get("vendor_name"),
        "vendor_verification_status": vendor.get("verification_status"),
        "vendor_is_verified": vendor.get("verification_status") == "verified",
        "vendor_payment_terms_days": vendor.get("payment_terms_days"),
        "invoice_number": inv.get("invoice_number"),
        "invoice_date": str(inv.get("invoice_date") or ""),
        "due_date": str(inv.get("due_date") or ""),
        "currency": inv.get("currency"),
        "total_amount": fmt(inv.get("total_amount")),
        "tax_amount": fmt(inv.get("tax_amount")),
        "purchase_order_linked": bool(inv.get("po_id")),
        "supplier_tax_id_shown_on_invoice": bool(ctx.get("facts", {}).get("tax_ids")),
        "has_itemised_lines": bool(ctx["items"]),
        "items": [
            {"item": i["item_name"], "quantity": str(i["quantity"]), "unit_price": str(i["unit_price"])}
            for i in ctx["items"]
        ],
    }


def retrieval_queries(facts: dict) -> list[str]:
    items = ", ".join(i["item"] for i in facts["items"][:5]) or "goods and services"
    return [
        f"approval and purchase order requirements for an invoice of {facts['total_amount']} {facts['currency']}",
        f"rules for purchasing {items}",
        "vendor verification and payment terms requirements",
        "invoice submission deadlines, tax and required invoice details",
    ]


def retrieve_clauses(cursor, facts: dict) -> list[dict]:
    """Round-robin over the questions, so a clause that only matches one
    specific question (e.g. catering limits) is not crowded out by
    generic clauses that score high for every question."""
    per_query = [
        [
            hit for hit in search_policy(cursor, query, k=PER_QUERY + 4, min_score=CLAUSE_MIN_SCORE)
            if not _PROCESS_SECTION.search(hit.get("heading") or "")
        ]
        for query in retrieval_queries(facts)
    ]
    seen, clauses = set(), []
    for rank in range(PER_QUERY + 2):
        for hits in per_query:
            if rank < len(hits) and hits[rank]["chunk_id"] not in seen and len(clauses) < MAX_CLAUSES:
                seen.add(hits[rank]["chunk_id"])
                clauses.append(hits[rank])
    return clauses


def contradicts_facts(details: str, facts: dict) -> bool:
    """True when a model finding states something the data proves false."""
    total = dec(str(facts.get("total_amount", "")).replace(",", ""))
    unit_prices = [dec(i["unit_price"]) for i in facts.get("items", []) if dec(i["unit_price"]) is not None]
    # "exceeds INR 500 per person" is about unit prices, not the invoice total
    compared = max(unit_prices) if _PER_UNIT.search(details) and unit_prices else total
    for match in _EXCEEDS.finditer(details):
        try:
            threshold = Decimal(match.group(1).replace(",", ""))
        except InvalidOperation:
            continue
        if compared is not None and compared <= threshold:
            return True
    if facts.get("supplier_tax_id_shown_on_invoice") and _NO_TAX_ID.search(details):
        return True
    if facts.get("vendor_is_verified") and _NOT_VERIFIED.search(details):
        return True
    if facts.get("purchase_order_linked") and _NO_PO.search(details):
        return True
    return False


def review_against_policy(cursor, ctx: dict) -> Check | None:
    """Advisory policy check, or None when no relevant clause exists."""
    facts = invoice_facts(ctx)
    clauses = retrieve_clauses(cursor, facts)
    if not clauses:
        return None

    payload = {
        "invoice": facts,
        "policy_clauses": [{"citation": c["citation"], "text": c["content"]} for c in clauses],
    }
    content = chat_completion(
        [
            {"role": "system", "content": POLICY_REVIEW_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload)},
        ],
        max_tokens=900,
        step_name="policy_review",
    )
    raw = parse_json_response(content)
    findings = raw.get("findings") if isinstance(raw, dict) else None
    if not isinstance(findings, list):
        raise AIAgentError("Policy review did not return a findings list")

    allowed = {c["citation"] for c in clauses}
    kept, worst, dropped = [], "pass", 0
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        citation = str(finding.get("citation", "")).strip()
        result = str(finding.get("result", "")).strip().lower()
        details = str(finding.get("details", "")).strip()[:300]
        if citation not in allowed or result not in RESULT_ORDER or not details:
            continue  # uncited or invented clauses are dropped
        if result != "pass" and contradicts_facts(details, facts):
            dropped += 1  # the model misread the facts
            continue
        result = "warning" if result == "fail" else result  # advisory only
        kept.append({"citation": citation, "result": result, "details": details})
        if RESULT_ORDER[result] > RESULT_ORDER[worst]:
            worst = result

    issues = [f"{k['details']} [{k['citation']}]" for k in kept if k["result"] != "pass"]
    details = (
        "[AI advisory] " + " ".join(issues)
        if issues
        else f"[AI advisory] No conflicts found with {len(clauses)} relevant policy clause(s)."
    )
    check = Check("policy", worst, details, {
        "clauses": [{"citation": c["citation"], "score": c["score"], "text": c["content"][:500]} for c in clauses],
        "findings": kept,
        "dropped_contradicting_facts": dropped,
    })
    return check
