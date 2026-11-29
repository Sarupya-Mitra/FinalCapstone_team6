"""
Human feedback on AI extraction.

When a clerk submits an invoice, the values the AI originally extracted are
compared with the values the clerk submitted (after their corrections),
field by field. Each comparison is stored in extraction_feedback, giving a
running per-field accuracy that can be broken down by how the text was read
(PDF text layer, OCR, vision). Invoices entered manually (no successful AI
run) produce no feedback.
"""
import json
from decimal import Decimal, InvalidOperation

HEADER_FIELDS = ("invoice_number", "invoice_date", "due_date", "currency",
                 "subtotal", "tax_amount", "total_amount", "po_number")


def _norm(field: str, value):
    if value is None or value == "":
        return None
    if field in ("subtotal", "tax_amount", "total_amount"):
        try:
            return str(Decimal(str(value)).quantize(Decimal("0.01")))
        except (InvalidOperation, ValueError):
            return str(value)
    if field in ("invoice_number", "po_number"):
        return "".join(ch for ch in str(value).upper() if ch.isalnum())
    return str(value)[:10] if field.endswith("date") else str(value).strip().upper()


def _items_signature(items) -> str:
    rows = []
    for item in items or []:
        try:
            qty = str(Decimal(str(item.get("quantity"))).normalize())
            price = str(Decimal(str(item.get("unit_price"))).quantize(Decimal("0.01")))
        except (InvalidOperation, ValueError, TypeError):
            qty, price = str(item.get("quantity")), str(item.get("unit_price"))
        rows.append(f"{str(item.get('item_name', '')).strip().lower()}|{qty}|{price}")
    return json.dumps(sorted(rows))


def compare(ai: dict, final: dict, final_items: list[dict]) -> list[tuple[str, str | None, str | None, bool]]:
    """[(field, ai_value, final_value, matched)] for the header fields and line items."""
    rows = []
    for field in HEADER_FIELDS:
        a, f = _norm(field, ai.get(field)), _norm(field, final.get(field))
        rows.append((field, a, f, a == f))
    ai_items, final_sig = ai.get("items") or [], _items_signature(final_items)
    rows.append(("line_items", _items_signature(ai_items), final_sig, _items_signature(ai_items) == final_sig))
    rows.append(("line_item_count", str(len(ai_items)), str(len(final_items)), len(ai_items) == len(final_items)))
    return rows


def record_extraction_feedback(cursor, invoice_id: int) -> int:
    """Store the comparison for a submitted invoice. Returns the number of fields."""
    cursor.execute(
        """
        SELECT run_id, extracted_json, text_source
        FROM extraction_runs
        WHERE invoice_id = %s AND status = 'success' AND extracted_json IS NOT NULL
        ORDER BY run_id DESC
        LIMIT 1
        """,
        (invoice_id,),
    )
    run = cursor.fetchone()
    if not run:
        return 0  # entered manually: nothing to learn from
    run_id, ai, text_source = run
    cursor.execute(
        """
        SELECT invoice_number, invoice_date, due_date, currency, subtotal, tax_amount, total_amount,
               (SELECT p.po_number FROM purchase_orders p WHERE p.po_id = i.po_id) AS po_number,
               po_reference
        FROM invoices i WHERE invoice_id = %s
        """,
        (invoice_id,),
    )
    cols = [d[0] for d in cursor.description]
    final = dict(zip(cols, cursor.fetchone()))
    final["po_number"] = final["po_reference"] or final["po_number"]
    cursor.execute(
        "SELECT item_name, quantity, unit_price FROM invoice_items WHERE invoice_id = %s ORDER BY line_no",
        (invoice_id,),
    )
    items = [dict(zip(("item_name", "quantity", "unit_price"), row)) for row in cursor.fetchall()]

    rows = compare(ai if isinstance(ai, dict) else json.loads(ai), final, items)
    for field, ai_value, final_value, matched in rows:
        cursor.execute(
            """
            INSERT INTO extraction_feedback
                (invoice_id, run_id, field_name, ai_value, final_value, matched, text_source)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (invoice_id, field_name) DO UPDATE SET
                run_id = EXCLUDED.run_id, ai_value = EXCLUDED.ai_value, final_value = EXCLUDED.final_value,
                matched = EXCLUDED.matched, text_source = EXCLUDED.text_source, created_at = now()
            """,
            (invoice_id, run_id, field, (ai_value or None) and ai_value[:2000],
             (final_value or None) and final_value[:2000], matched, text_source),
        )
    return len(rows)
