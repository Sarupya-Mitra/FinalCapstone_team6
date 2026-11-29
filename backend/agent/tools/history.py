"""
get_vendor_history() and detect_anomalies(): unusual amounts, price
increases and billing patterns compared with the vendor's own history.
"""
from datetime import date
from decimal import Decimal
from statistics import mean, pstdev

from app.db.database import fetch_all_dicts
from agent.tools.common import Check, Findings, as_date, dec, fmt, normalize_item, pct_change
from agent.tools.rules import (
    ANOMALY_BURST_COUNT,
    ANOMALY_BURST_DAYS,
    ANOMALY_MIN_HISTORY,
    ANOMALY_PRICE_FAIL_PCT,
    ANOMALY_PRICE_WARN_PCT,
    ANOMALY_ROUND_AMOUNT,
    ANOMALY_TOTAL_MULTIPLE,
    ANOMALY_TOTAL_ZSCORE,
)


def get_vendor_history(cursor, vendor_id: int, exclude_invoice_id: int | None = None) -> dict:
    """The vendor's past invoices and the last price paid per item."""
    cursor.execute(
        """
        SELECT invoice_id, invoice_number, invoice_date, total_amount, currency, status
        FROM invoices
        WHERE vendor_id = %s
          AND invoice_id <> COALESCE(%s, -1)
          AND status IN ('pending_approval', 'discrepancy', 'approved')
          AND duplicate_of_invoice_id IS NULL
          AND total_amount IS NOT NULL
        ORDER BY invoice_date NULLS LAST, invoice_id
        """,
        (vendor_id, exclude_invoice_id),
    )
    invoices = fetch_all_dicts(cursor)

    # Last APPROVED price per item; PO prices are the fallback reference
    cursor.execute(
        """
        SELECT DISTINCT ON (lower(ii.item_name))
               ii.item_name, ii.unit_price, i.invoice_date, i.invoice_number, 'invoice' AS source
        FROM invoice_items ii
        JOIN invoices i ON i.invoice_id = ii.invoice_id
        WHERE i.vendor_id = %s
          AND i.status = 'approved'
          AND i.invoice_id <> COALESCE(%s, -1)
        ORDER BY lower(ii.item_name), i.invoice_date DESC NULLS LAST, i.invoice_id DESC
        """,
        (vendor_id, exclude_invoice_id),
    )
    prices = fetch_all_dicts(cursor)
    return {"invoices": invoices, "last_prices": prices}


def detect_anomalies(ctx: dict, history: dict, today: date | None = None) -> Check:
    invoice, items = ctx["invoice"], ctx["items"]
    today = today or date.today()
    f = Findings("anomaly")
    past = [i for i in history["invoices"] if i["currency"] == invoice["currency"]]
    totals = [dec(i["total_amount"]) for i in past]
    total = dec(invoice["total_amount"])
    inv_date = as_date(invoice["invoice_date"])
    f.evidence = {"history_invoices": len(past)}

    # --- unusual total
    if total is not None and len(totals) >= ANOMALY_MIN_HISTORY:
        avg = Decimal(str(mean(totals)))
        sd = Decimal(str(pstdev(totals)))
        f.evidence.update({"mean_total": fmt(avg), "stdev_total": fmt(sd), "max_total": fmt(max(totals))})
        if sd > 0 and (total - avg) / sd > ANOMALY_TOTAL_ZSCORE:
            f.add("warning", f"Total {fmt(total)} is far above this vendor's usual {fmt(avg)} (>{ANOMALY_TOTAL_ZSCORE} std-dev).")
        elif total > max(totals) * ANOMALY_TOTAL_MULTIPLE:
            f.add("warning", f"Total {fmt(total)} is more than {ANOMALY_TOTAL_MULTIPLE}x the largest past invoice ({fmt(max(totals))}).")

    # --- price increases vs last approved price
    last = {normalize_item(p["item_name"]): p for p in history["last_prices"]}
    increases = []
    for item in items:
        ref = last.get(normalize_item(item["item_name"]))
        if not ref:
            continue
        change = pct_change(dec(item["unit_price"]), dec(ref["unit_price"]))
        if change is None or change <= ANOMALY_PRICE_WARN_PCT:
            continue
        increases.append({"item": item["item_name"], "price": str(item["unit_price"]),
                          "last_price": str(ref["unit_price"]), "change_pct": str(change),
                          "last_invoice": ref["invoice_number"]})
        level = "fail" if change > ANOMALY_PRICE_FAIL_PCT else "warning"
        f.add(level, f"'{item['item_name']}' price {fmt(item['unit_price'])} is up {change}% on the last approved price {fmt(ref['unit_price'])}.")
    if increases:
        f.evidence["price_increases"] = increases

    # --- billing patterns
    if inv_date:
        window = [i for i in history["invoices"]
                  if (d := as_date(i["invoice_date"])) and abs((d - inv_date).days) <= ANOMALY_BURST_DAYS]
        if len(window) + 1 >= ANOMALY_BURST_COUNT:
            f.add("warning", f"{len(window) + 1} invoices from this vendor within {ANOMALY_BURST_DAYS} days.")
        if inv_date > today:
            f.add("fail", f"Invoice date {inv_date} is in the future.")
        due = as_date(invoice.get("due_date"))
        if due and due < inv_date:
            f.add("warning", f"Due date {due} is before the invoice date {inv_date}.")
    # A round total only means something for a lump sum without a breakdown
    lump_sum = not items or (len(items) == 1 and dec(items[0]["quantity"]) == 1)
    if total is not None and total >= ANOMALY_ROUND_AMOUNT and total % 1000 == 0 and lump_sum:
        f.add("warning", f"Total {fmt(total)} is a round lump sum without an itemised breakdown.")

    if not past:
        return f.to_check("First invoice from this vendor: no history to compare against.")
    return f.to_check(f"Amounts, prices and billing pattern are in line with {len(past)} past invoice(s).")
