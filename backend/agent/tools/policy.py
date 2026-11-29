"""
check_policy_rules(): the machine-checkable parts of the procurement
policies, evaluated deterministically.

Thresholds live in the policy_rules table (editable by auditors, later by
admins), and every finding cites the policy clause it enforces, with the
clause text, so the approver can see *why* it is a rule.
"""
from datetime import date

from app.db.database import fetch_all_dicts
from agent.rag.store import get_clause
from agent.tools.common import Check, Findings, as_date, dec, fmt


def load_rules(cursor) -> list[dict]:
    cursor.execute(
        """
        SELECT rule_key, description, params, severity, document_id, clause_ref
        FROM policy_rules
        WHERE active
        ORDER BY rule_id
        """
    )
    return fetch_all_dicts(cursor)


def _amount_limit(params: dict, currency: str | None):
    """Rules give limits per currency: {"amounts": {"INR": 10000, "USD": 150}}."""
    amounts = params.get("amounts") or {}
    value = amounts.get((currency or "").upper())
    return dec(value) if value is not None else None


def evaluate_rule(rule: dict, ctx: dict, today: date) -> tuple[str, str] | None:
    """Returns (result, message) when the rule is breached, else None."""
    invoice, vendor = ctx["invoice"], ctx["vendor"] or {}
    params = rule["params"] or {}
    key = rule["rule_key"]
    currency = invoice.get("currency")
    total = dec(invoice.get("total_amount"))

    if key == "po_required_above":
        limit = _amount_limit(params, currency)
        if limit is not None and total is not None and total > limit and not invoice.get("po_id"):
            return rule["severity"], f"A purchase order is required above {fmt(limit)} {currency}; this invoice is {fmt(total)} with no PO."

    elif key == "unverified_vendor_limit":
        limit = _amount_limit(params, currency)
        if (limit is not None and total is not None and total > limit
                and vendor.get("verification_status") != "verified"):
            return rule["severity"], f"Invoices above {fmt(limit)} {currency} need a verified vendor; this vendor is {vendor.get('verification_status')}."

    elif key == "max_invoice_age_days":
        days = params.get("days")
        inv_date = as_date(invoice.get("invoice_date"))
        if days and inv_date and (today - inv_date).days > int(days):
            return rule["severity"], f"Invoice is {(today - inv_date).days} days old; invoices must be submitted within {days} days."

    elif key == "allowed_currencies":
        allowed = [c.upper() for c in params.get("currencies") or []]
        if allowed and currency and currency.upper() not in allowed:
            return rule["severity"], f"Currency {currency} is not an approved payment currency ({', '.join(allowed)})."

    elif key == "payment_terms_match":
        inv_date, due = as_date(invoice.get("invoice_date")), as_date(invoice.get("due_date"))
        agreed = vendor.get("payment_terms_days")
        tolerance = int(params.get("tolerance_days", 0))
        if inv_date and due and agreed is not None and (due - inv_date).days < agreed - tolerance:
            return rule["severity"], f"Invoice asks for payment in {(due - inv_date).days} days; the agreed terms are {agreed} days."

    elif key == "tax_required_above":
        limit = _amount_limit(params, currency)
        tax = dec(invoice.get("tax_amount"))
        if limit is not None and total is not None and total > limit and not tax:
            return rule["severity"], f"Invoices above {fmt(limit)} {currency} must show tax; no tax is stated."

    return None


def check_policy_rules(cursor, ctx: dict, today: date | None = None) -> Check:
    today = today or date.today()
    f = Findings("policy")
    rules = load_rules(cursor)
    f.evidence = {"rules_evaluated": [r["rule_key"] for r in rules], "breaches": []}
    if not rules:
        return Check("policy", "pass", "No active policy rules are configured.", f.evidence)

    for rule in rules:
        breach = evaluate_rule(rule, ctx, today)
        if not breach:
            continue
        result, message = breach
        clause = get_clause(cursor, rule["document_id"], rule["clause_ref"])
        citation = clause["citation"] if clause else rule["clause_ref"]
        f.add(result, f"{message}" + (f" [{citation}]" if citation else ""))
        f.evidence["breaches"].append({
            "rule": rule["rule_key"], "result": result, "message": message,
            "citation": citation, "clause": clause["content"] if clause else None,
        })

    return f.to_check(f"Invoice complies with all {len(rules)} active policy rules.")
