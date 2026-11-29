"""
check_budget(): would this invoice take its cost center over budget?

Budgets are per cost center, fiscal year (April-March) and currency.
Spend counted against a budget = invoices of that cost center in the same
fiscal year and currency that are pending approval or approved (not
duplicates), plus this invoice. Raw SQL; the warning level is the
admin setting budget_warning_pct.
"""
from datetime import date
from decimal import Decimal

from app.services.settings_store import get_setting
from agent.tools.common import Check, Findings, as_date, dec, fmt


def fiscal_year(day: date) -> int:
    """Indian fiscal year: FY 2026 runs from 1 Apr 2026 to 31 Mar 2027."""
    return day.year if day.month >= 4 else day.year - 1


def fiscal_bounds(year: int) -> tuple[date, date]:
    return date(year, 4, 1), date(year + 1, 3, 31)


def budget_position(cursor, cost_center_id: int, year: int, currency: str, exclude_invoice_id: int | None = None) -> dict:
    """Budget, committed spend and remaining for one cost center/year/currency."""
    start, end = fiscal_bounds(year)
    cursor.execute(
        """
        SELECT b.amount, cc.code, cc.name
        FROM cost_centers cc
        LEFT JOIN budgets b ON b.cost_center_id = cc.cost_center_id
                           AND b.fiscal_year = %s AND b.currency = %s
        WHERE cc.cost_center_id = %s
        """,
        (year, currency, cost_center_id),
    )
    row = cursor.fetchone()
    budget, code, name = row if row else (None, None, None)
    cursor.execute(
        """
        SELECT COALESCE(SUM(total_amount) FILTER (WHERE status = 'approved'), 0),
               COALESCE(SUM(total_amount) FILTER (WHERE status IN ('pending_approval', 'discrepancy')), 0)
        FROM invoices
        WHERE cost_center_id = %s
          AND currency = %s
          AND invoice_date BETWEEN %s AND %s
          AND duplicate_of_invoice_id IS NULL
          AND invoice_id <> COALESCE(%s, -1)
        """,
        (cost_center_id, currency, start, end, exclude_invoice_id),
    )
    approved, pending = cursor.fetchone()
    return {"cost_center": code, "cost_center_name": name, "fiscal_year": year, "currency": currency,
            "budget": budget, "approved": Decimal(approved), "pending": Decimal(pending)}


def check_budget(cursor, ctx: dict) -> Check:
    invoice = ctx["invoice"]
    f = Findings("budget")
    cost_center_id = invoice.get("cost_center_id")
    total = dec(invoice.get("total_amount"))
    day = as_date(invoice.get("invoice_date"))
    if not cost_center_id:
        return Check("budget", "pass", "No cost center assigned; budget not checked.", {})
    if total is None or day is None:
        return Check("budget", "pass", "No total or invoice date; budget not checked.", {})

    pos = budget_position(cursor, cost_center_id, fiscal_year(day), invoice["currency"], invoice["invoice_id"])
    label = f"{pos['cost_center']} FY{pos['fiscal_year']}"
    if pos["budget"] is None:
        f.add("warning", f"Cost center {label} has no {invoice['currency']} budget.")
        f.evidence = {k: str(v) for k, v in pos.items()}
        return f.to_check("")

    budget = Decimal(pos["budget"])
    projected = pos["approved"] + pos["pending"] + total
    used_pct = (projected / budget * 100).quantize(Decimal("0.1")) if budget else Decimal("100")
    f.evidence = {**{k: str(v) for k, v in pos.items()}, "this_invoice": str(total),
                  "projected": str(projected), "used_pct": str(used_pct)}
    warn_at = Decimal(str(get_setting("budget_warning_pct")))
    if projected > budget:
        f.add("warning", f"Takes {label} over budget: {fmt(projected)} of {fmt(budget)} {invoice['currency']} ({used_pct}%).")
    elif used_pct >= warn_at:
        f.add("warning", f"{label} would be at {used_pct}% of its {fmt(budget)} {invoice['currency']} budget.")
    return f.to_check(f"Within budget: {label} at {used_pct}% of {fmt(budget)} {invoice['currency']}.")
