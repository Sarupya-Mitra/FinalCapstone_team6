"""
Deterministic procurement helpers shared by the PO / GRN / vendor / invoice
routers (and, from Phase 2, by the agent tools).

All database access is raw SQL on a psycopg2 cursor supplied by the caller,
so every helper runs inside the caller's transaction.
"""
import hashlib
import hmac
import re
from decimal import ROUND_HALF_UP, Decimal

from app.core.config import settings

CENT = Decimal("0.01")
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]")

# PO statuses that are derived from goods receipts
_DERIVED_PO_STATUSES = ("open", "partially_received", "received")


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def normalize_po_number(value: str | None) -> str:
    """'po-2026/0001 ' -> 'PO20260001' (same rule as ix_po_number_normalized)."""
    return _NON_ALNUM.sub("", value or "").upper()


# ------------------------------------------------------------------
# Bank details
# ------------------------------------------------------------------
def _bank_hash_key() -> bytes:
    return (settings.BANK_HASH_SECRET or settings.JWT_SECRET_KEY).encode("utf-8")


def normalize_bank_account(number: str) -> str:
    return _NON_ALNUM.sub("", number or "").upper()


def hash_bank_account(number: str) -> tuple[str, str]:
    """
    Returns (last4, keyed_hash) for a bank account number.

    The full number is never stored. A keyed HMAC (not a plain hash) is
    used so short account numbers cannot be brute-forced from the database.
    """
    normalized = normalize_bank_account(number)
    if len(normalized) < 6:
        raise ValueError("Bank account number is too short")
    digest = hmac.new(_bank_hash_key(), normalized.encode("utf-8"), hashlib.sha256).hexdigest()
    last4 = re.sub(r"\D", "", normalized)[-4:]
    return (last4 if len(last4) == 4 else None), digest


def bank_account_matches(number: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    try:
        _, digest = hash_bank_account(number)
    except ValueError:
        return False
    return hmac.compare_digest(digest, stored_hash)


# ------------------------------------------------------------------
# Purchase orders
# ------------------------------------------------------------------
def compute_po_lines(items: list) -> tuple[list[dict], Decimal]:
    """Line totals are always computed here, never trusted from the client."""
    lines, subtotal = [], Decimal("0")
    for line_no, item in enumerate(items, start=1):
        quantity = Decimal(str(item.quantity))
        unit_price = money(item.unit_price)
        line_total = money(quantity * unit_price)
        subtotal += line_total
        lines.append({
            "line_no": line_no,
            "item_name": item.item_name.strip(),
            "quantity": quantity,
            "unit_price": unit_price,
            "line_total": line_total,
        })
    return lines, money(subtotal)


def refresh_po_status(cursor, po_id: int) -> str | None:
    """
    Recompute open / partially_received / received from the GRNs.
    Closed and cancelled POs are left untouched. Returns the new status.
    """
    cursor.execute(
        """
        UPDATE purchase_orders po
        SET status = CASE
                WHEN r.accepted_lines = 0 AND r.any_received = 0 THEN 'open'
                WHEN r.accepted_lines = r.total_lines           THEN 'received'
                ELSE 'partially_received'
            END,
            updated_at = now()
        FROM (
            SELECT COUNT(*)                                             AS total_lines,
                   COUNT(*) FILTER (WHERE quantity_accepted >= quantity_ordered) AS accepted_lines,
                   COUNT(*) FILTER (WHERE quantity_received > 0)        AS any_received
            FROM po_item_receipts
            WHERE po_id = %s
        ) r
        WHERE po.po_id = %s
          AND po.status IN %s
        RETURNING po.status
        """,
        (po_id, po_id, _DERIVED_PO_STATUSES),
    )
    row = cursor.fetchone()
    return row[0] if row else None


def find_po_for_vendor(cursor, vendor_id: int, po_reference: str | None) -> int | None:
    """PO id for a printed PO number, restricted to the same vendor."""
    normalized = normalize_po_number(po_reference)
    if not normalized:
        return None
    cursor.execute(
        """
        SELECT po_id
        FROM purchase_orders
        WHERE upper(regexp_replace(po_number, '[^A-Za-z0-9]', '', 'g')) = %s
          AND vendor_id = %s
          AND status <> 'cancelled'
        LIMIT 1
        """,
        (normalized, vendor_id),
    )
    row = cursor.fetchone()
    return row[0] if row else None


def apply_po_reference(cursor, invoice_id: int, po_reference: str | None) -> int | None:
    """
    Store the PO number printed on an invoice and, if the invoice is not
    linked yet, link it to the matching PO of the same vendor.
    A link set manually by the clerk is never overwritten.
    Returns the linked po_id (or None).
    """
    reference = (po_reference or "").strip()[:50] or None
    cursor.execute(
        """
        UPDATE invoices i
        SET po_reference = COALESCE(%s, i.po_reference),
            cost_center_id = COALESCE(
                i.cost_center_id,
                (
                    SELECT p.cost_center_id
                    FROM purchase_orders p
                    WHERE upper(regexp_replace(p.po_number, '[^A-Za-z0-9]', '', 'g')) = %s
                      AND p.vendor_id = i.vendor_id
                      AND p.status <> 'cancelled'
                    LIMIT 1
                )
            ),
            po_id = COALESCE(
                i.po_id,
                (
                    SELECT p.po_id
                    FROM purchase_orders p
                    WHERE upper(regexp_replace(p.po_number, '[^A-Za-z0-9]', '', 'g')) = %s
                      AND p.vendor_id = i.vendor_id
                      AND p.status <> 'cancelled'
                    LIMIT 1
                )
            )
        WHERE i.invoice_id = %s
        RETURNING i.po_id
        """,
        (reference, normalize_po_number(reference), normalize_po_number(reference), invoice_id),
    )
    row = cursor.fetchone()
    return row[0] if row else None
