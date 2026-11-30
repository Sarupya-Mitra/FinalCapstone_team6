"""
Invoice adjustments: discounts, charges and the tax breakdown
(table invoice_adjustments, migration 012).

    net total = subtotal - discounts + charges + tax_amount

Tax lines (kind 'tax') are the breakdown of invoices.tax_amount, which stays
the total tax, so they are not added a second time.
"""
import json
from decimal import Decimal

from app.db.database import fetch_all_dicts

ZERO = Decimal("0")
CENT = Decimal("0.01")


def _dec(value) -> Decimal:
    return ZERO if value is None else Decimal(str(value))


def _get(adjustment, field):
    return adjustment[field] if isinstance(adjustment, dict) else getattr(adjustment, field)


def sums(adjustments) -> dict[str, Decimal]:
    """Total amount per kind: {'discount': .., 'charge': .., 'tax': ..}."""
    totals = {"discount": ZERO, "charge": ZERO, "tax": ZERO}
    for a in adjustments or []:
        totals[_get(a, "kind")] += _dec(_get(a, "amount"))
    return totals


def expected_total(subtotal, tax_amount, adjustments) -> Decimal:
    """subtotal - discounts + charges + tax_amount."""
    s = sums(adjustments)
    return _dec(subtotal) - s["discount"] + s["charge"] + _dec(tax_amount)


def describe_formula(adjustments) -> str:
    """'subtotal - discounts + charges + tax', naming only the parts present."""
    s = sums(adjustments)
    parts = ["subtotal"]
    if s["discount"]:
        parts.append("- discounts")
    if s["charge"]:
        parts.append("+ charges")
    parts.append("+ tax")
    return " ".join(parts)


def load_adjustments(cursor, invoice_id: int) -> list[dict]:
    cursor.execute(
        """
        SELECT adjustment_id, line_no, kind, label, amount, source
        FROM invoice_adjustments
        WHERE invoice_id = %s
        ORDER BY line_no
        """,
        (invoice_id,),
    )
    return fetch_all_dicts(cursor)


def _signature(adjustments) -> list[tuple]:
    return [(_get(a, "kind"), str(_get(a, "label")).strip(), _dec(_get(a, "amount")).quantize(CENT))
            for a in adjustments or []]


def as_json(adjustments) -> str:
    return json.dumps([{"kind": k, "label": l, "amount": str(a)} for k, l, a in _signature(adjustments)])


def replace_adjustments(cursor, invoice_id: int, adjustments, source: str = "ai") -> bool:
    """
    Replace the invoice's adjustments with `adjustments` (in order).
    Returns True when anything changed. Unchanged lists keep their rows
    (and their 'ai' source).
    """
    existing = load_adjustments(cursor, invoice_id)
    if _signature(existing) == _signature(adjustments):
        return False
    cursor.execute("DELETE FROM invoice_adjustments WHERE invoice_id = %s", (invoice_id,))
    for line_no, a in enumerate(adjustments or [], start=1):
        cursor.execute(
            """
            INSERT INTO invoice_adjustments (invoice_id, line_no, kind, label, amount, source)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (invoice_id, line_no, _get(a, "kind"), str(_get(a, "label")).strip()[:100],
             _dec(_get(a, "amount")), source),
        )
    return True
