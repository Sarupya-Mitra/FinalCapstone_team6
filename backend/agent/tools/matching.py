"""
PO matching (invoice vs purchase order) and three-way matching
(invoice vs purchase order vs goods received).
"""
from decimal import Decimal

from agent.tools.common import Check, Findings, dec, fmt, fmt_qty, match_items, normalize_number, pct_change
from app.services.settings_store import get_setting


def _within(value: Decimal, limit: Decimal, tolerance_pct: Decimal) -> bool:
    return value <= limit * (1 + tolerance_pct / 100)


def _billed_before(po: dict) -> dict[int, Decimal]:
    """Quantity already billed per PO line by other invoices of the same PO.

    Each earlier invoice is matched separately, because several invoices
    may bill the same PO line.
    """
    by_invoice: dict[int, list] = {}
    for line in po.get("previously_billed", []):
        by_invoice.setdefault(line["invoice_id"], []).append(line)
    billed: dict[int, Decimal] = {}
    for lines in by_invoice.values():
        pairs, _, _ = match_items(lines, po["lines"])
        for invoice_line, po_line, _ in pairs:
            billed[po_line["po_item_id"]] = billed.get(po_line["po_item_id"], Decimal(0)) + dec(invoice_line["quantity"])
    return billed


def match_purchase_order(ctx: dict) -> Check:
    invoice, items, po = ctx["invoice"], ctx["items"], ctx["po"]
    f = Findings("po_match")

    if po is None:
        reference = invoice.get("po_reference")
        if reference:
            f.add(
                "fail",
                f"The invoice quotes PO {reference}, but no purchase order with that number exists "
                f"for this vendor.",
            )
        else:
            f.add("warning", "No purchase order is linked to this invoice.")
        f.evidence = {"po_reference": reference}
        return f.to_check("")

    f.evidence = {"po_id": po["po_id"], "po_number": po["po_number"], "lines": []}

    if po["vendor_id"] != invoice["vendor_id"]:
        f.add("fail", f"PO {po['po_number']} belongs to a different vendor.")
    if po["status"] == "cancelled":
        f.add("fail", f"PO {po['po_number']} is cancelled.")
    if invoice["currency"] and po["currency"] and invoice["currency"] != po["currency"]:
        f.add("fail", f"Invoice currency {invoice['currency']} differs from PO currency {po['currency']}.")
    reference = invoice.get("po_reference")
    if reference and normalize_number(reference) != normalize_number(po["po_number"]):
        f.add("warning", f"The invoice quotes {reference} but is linked to {po['po_number']}.")

    pairs, extra_lines, _ = match_items(items, po["lines"])
    price_tolerance = Decimal(str(get_setting("po_price_tolerance_pct")))
    qty_tolerance = Decimal(str(get_setting("po_qty_tolerance_pct")))
    billed_before = _billed_before(po)

    for line in extra_lines:
        f.add("fail", f"'{line['item_name']}' is not on PO {po['po_number']}.")
        f.evidence["lines"].append({"item": line["item_name"], "issue": "not_on_po"})

    for inv_line, po_line, score in pairs:
        qty = dec(inv_line["quantity"])
        price = dec(inv_line["unit_price"])
        ordered = dec(po_line["quantity_ordered"])
        po_price = dec(po_line["unit_price"])
        already = billed_before.get(po_line["po_item_id"], Decimal(0))
        change = pct_change(price, po_price)
        f.evidence["lines"].append({
            "item": inv_line["item_name"], "po_item": po_line["item_name"], "name_match": score,
            "quantity": str(qty), "ordered": str(ordered), "billed_before": str(already),
            "unit_price": str(price), "po_unit_price": str(po_price),
            "price_change_pct": str(change) if change is not None else None,
        })

        if not _within(price, po_price, price_tolerance):
            f.add(
                "fail",
                f"'{inv_line['item_name']}' billed at {fmt(price)} vs PO price {fmt(po_price)} (+{change}%).",
            )
        if not _within(already + qty, ordered, qty_tolerance):
            extra = f" (plus {fmt_qty(already)} on earlier invoices)" if already else ""
            f.add(
                "fail",
                f"'{inv_line['item_name']}': {fmt_qty(qty)} billed{extra} vs {fmt_qty(ordered)} ordered.",
            )

    return f.to_check(
        f"All {len(pairs)} line(s) match PO {po['po_number']} on item, quantity and price "
        f"(price tolerance {price_tolerance}%)."
    )


def three_way_match(ctx: dict) -> Check:
    items, po = ctx["items"], ctx["po"]
    f = Findings("three_way_match")

    if po is None:
        f.add("warning", "Three-way match not possible: no purchase order is linked.")
        return f.to_check("")

    f.evidence = {
        "po_number": po["po_number"],
        "grns": sorted({g["grn_number"] for g in po.get("grns", [])}),
        "lines": [],
    }
    if not po.get("grn_count"):
        f.add("fail", f"No goods have been received against PO {po['po_number']} yet.")
        return f.to_check("")

    qty_tolerance = Decimal(str(get_setting("po_qty_tolerance_pct")))
    pairs, _, _ = match_items(items, po["lines"])
    billed_before = _billed_before(po)
    for inv_line, po_line, _ in pairs:
        qty = dec(inv_line["quantity"])
        accepted = dec(po_line["quantity_accepted"])
        received = dec(po_line["quantity_received"])
        rejected = dec(po_line["quantity_rejected"])
        already = billed_before.get(po_line["po_item_id"], Decimal(0))
        f.evidence["lines"].append({
            "item": inv_line["item_name"], "billed": str(qty), "billed_before": str(already),
            "received": str(received), "rejected": str(rejected), "accepted": str(accepted),
        })
        if not _within(already + qty, accepted, qty_tolerance):
            detail = f"{fmt_qty(received)} received"
            if rejected:
                detail += f", {fmt_qty(rejected)} rejected"
            extra = f" (plus {fmt_qty(already)} on earlier invoices)" if already else ""
            f.add(
                "fail",
                f"'{inv_line['item_name']}': {fmt_qty(qty)} billed{extra} but only {fmt_qty(accepted)} "
                f"accepted ({detail}).",
            )

    if not pairs:
        f.add("warning", "No invoice line could be matched to a received PO line.")

    return f.to_check(
        f"Billed quantities are covered by goods received and accepted "
        f"({', '.join(f.evidence['grns'])})."
    )
