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


def find_pos_by_items(cursor, vendor_id: int, items: list) -> list[int]:
    """
    The vendor's best-matching open POs for an invoice's lines, by tier:
      1. same item names + quantities, and the same unit prices
      2. same item names + quantities (a price difference is for the PO check to report)
      3. invoice lines are a subset of the PO, with the same unit prices
      4. invoice lines are a subset of the PO
    Returns the POs of the first tier that has any (more than one = ambiguous).
    Cancelled and closed POs are never considered. Names compare case-insensitively.
    """
    def key(name):
        return (name or "").strip().casefold()

    wanted = {(key(i.item_name), Decimal(str(i.quantity))) for i in items or []}
    prices = {(key(i.item_name), Decimal(str(i.quantity))): money(i.unit_price)
              for i in items or [] if getattr(i, "unit_price", None) is not None}
    if not wanted:
        return []
    cursor.execute(
        """
        SELECT p.po_id, poi.item_name, poi.quantity, poi.unit_price
        FROM purchase_orders p
        JOIN purchase_order_items poi ON poi.po_id = p.po_id
        WHERE p.vendor_id = %s AND p.status NOT IN ('cancelled', 'closed')
        """,
        (vendor_id,),
    )
    pos: dict[int, dict] = {}
    for po_id, name, qty, price in cursor.fetchall():
        pos.setdefault(po_id, {})[(key(name), Decimal(str(qty)))] = money(price)

    def same_prices(po_lines):
        return all(po_lines.get(line) == price for line, price in prices.items())

    tiers = [
        lambda l: set(l) == wanted and same_prices(l),
        lambda l: set(l) == wanted,
        lambda l: wanted <= set(l) and same_prices(l),
        lambda l: wanted <= set(l),
    ]
    for test in tiers:
        hits = sorted(po_id for po_id, po_lines in pos.items() if test(po_lines))
        if hits:
            return hits
    return []


def auto_link_po_by_items(cursor, invoice_id: int, vendor_id: int, items: list) -> int | None:
    """
    For an invoice that prints no PO number: link the vendor's purchase order
    whose lines contain every invoice line (find_pos_by_items). Links only
    when exactly one PO qualifies, so an ambiguous match is left for the
    clerk. Prices are not compared: a price difference is what the PO match
    check should report, not a reason to miss the link.
    Returns the linked po_id (or None).
    """
    matches = find_pos_by_items(cursor, vendor_id, items)
    if len(matches) != 1:
        return None
    cursor.execute(
        """
        UPDATE invoices i
        SET po_id = %s,
            cost_center_id = COALESCE(i.cost_center_id,
                                      (SELECT cost_center_id FROM purchase_orders WHERE po_id = %s))
        WHERE i.invoice_id = %s AND i.po_id IS NULL
        RETURNING i.po_id
        """,
        (matches[0], matches[0], invoice_id),
    )
    row = cursor.fetchone()
    return row[0] if row else None
