"""
check_duplicates(): invoices that are probably the same bill even though the
invoice number or formatting differs.

Exact duplicates (same vendor + same invoice number) are already caught by
the original 'duplicate' check; this looks for the near misses.
"""
from app.db.database import fetch_all_dicts
from agent.tools.common import Check, Findings, as_date, dec, fmt, items_overlap, normalize_number, similarity
from agent.tools.rules import (
    DUP_DATE_WINDOW_DAYS,
    DUP_ITEMS_SIMILARITY,
    DUP_NUMBER_SIMILARITY,
    DUP_TOTAL_TOLERANCE_PCT,
)


def find_duplicate_candidates(cursor, invoice: dict) -> list[dict]:
    """Same-vendor invoices with a similar total, plus other vendors' invoices
    with the same normalised number and total (a re-billed invoice)."""
    total = dec(invoice["total_amount"])
    if total is None:
        return []
    low = total * (1 - DUP_TOTAL_TOLERANCE_PCT / 100)
    high = total * (1 + DUP_TOTAL_TOLERANCE_PCT / 100)
    cursor.execute(
        """
        SELECT invoice_id, vendor_id, invoice_number, invoice_date, total_amount, status
        FROM invoices
        WHERE invoice_id <> %s
          AND status <> 'rejected'
          AND total_amount BETWEEN %s AND %s
          AND (duplicate_of_invoice_id IS NULL OR duplicate_of_invoice_id <> %s)
        ORDER BY invoice_id
        LIMIT 200
        """,
        (invoice["invoice_id"], low, high, invoice["invoice_id"]),
    )
    candidates = fetch_all_dicts(cursor)
    ids = [c["invoice_id"] for c in candidates]
    items_by_invoice: dict[int, list] = {i: [] for i in ids}
    if ids:
        cursor.execute(
            """
            SELECT invoice_id, item_name, quantity, unit_price
            FROM invoice_items
            WHERE invoice_id = ANY(%s)
            """,
            (ids,),
        )
        for row in fetch_all_dicts(cursor):
            items_by_invoice[row["invoice_id"]].append(row)
    for c in candidates:
        c["items"] = items_by_invoice[c["invoice_id"]]
    return candidates


def score_candidate(invoice: dict, items: list[dict], candidate: dict) -> dict:
    number_sim = similarity(normalize_number(invoice["invoice_number"]), normalize_number(candidate["invoice_number"]))
    a, b = as_date(invoice["invoice_date"]), as_date(candidate["invoice_date"])
    days_apart = abs((a - b).days) if a and b else None
    return {
        "invoice_id": candidate["invoice_id"],
        "invoice_number": candidate["invoice_number"],
        "same_vendor": candidate["vendor_id"] == invoice["vendor_id"],
        "total": str(candidate["total_amount"]),
        "number_similarity": round(number_sim, 2),
        "items_overlap": round(items_overlap(items, candidate["items"]), 2),
        "days_apart": days_apart,
    }


def check_duplicates(cursor, ctx: dict) -> Check:
    invoice, items = ctx["invoice"], ctx["items"]
    f = Findings("semantic_duplicate")
    f.evidence = {"candidates": []}

    if dec(invoice["total_amount"]) is None:
        return Check("semantic_duplicate", "pass", "No total to compare; semantic duplicate check skipped.")

    for candidate in find_duplicate_candidates(cursor, invoice):
        if candidate["invoice_id"] == invoice.get("duplicate_of_invoice_id"):
            continue  # already reported by the exact 'duplicate' check
        s = score_candidate(invoice, items, candidate)
        near_in_time = s["days_apart"] is None or s["days_apart"] <= DUP_DATE_WINDOW_DAYS
        similar_number = s["number_similarity"] >= DUP_NUMBER_SIMILARITY
        similar_items = s["items_overlap"] >= DUP_ITEMS_SIMILARITY
        label = f"invoice #{s['invoice_id']} ({s['invoice_number'] or 'no number'}, total {fmt(s['total'])})"

        if s["same_vendor"]:
            if near_in_time and (similar_items or similar_number):
                why = ", ".join(
                    part for part, ok in [
                        (f"{int(s['items_overlap'] * 100)}% of line items identical", similar_items),
                        (f"invoice number {int(s['number_similarity'] * 100)}% similar", similar_number),
                    ] if ok
                )
                f.add("fail", f"Probable duplicate of {label}: same vendor and total, {why}.")
                f.evidence["candidates"].append(s)
            elif near_in_time:
                f.add("warning", f"Same vendor and total as {label} within {DUP_DATE_WINDOW_DAYS} days.")
                f.evidence["candidates"].append(s)
        elif s["number_similarity"] == 1.0:
            f.add("warning", f"Same invoice number and total as {label} from a different vendor.")
            f.evidence["candidates"].append(s)

    return f.to_check("No similar invoices found (same vendor, total, dates and line items compared).")
