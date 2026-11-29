"""
Generate the procurement scenario invoice PDFs (PO / GRN / vendor checks).

Writes sample_data/pdfs/procurement/p01_*.pdf ... and a manifest.json that
states what each invoice is expected to trigger. The purchase orders and
GRNs they refer to are seeded by sample_data/seed_procurement.py from the
same data (sample_data/procurement_data.py).

Run (from the backend folder):
    python sample_data/create_procurement_samples.py

All vendors, numbers and bank accounts are fictional.
"""
import json
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sample_data.create_sample_invoices import fitz, fmt_money, money, rtext, text  # noqa: E402
from sample_data.procurement_data import SCENARIOS, VENDORS  # noqa: E402

OUTPUT_DIR = Path(__file__).parent / "pdfs" / "procurement"
VENDOR_BY_NAME = {v["vendor_name"]: v for v in VENDORS}


def build(scenario: dict) -> dict:
    items = [
        {"name": name, "qty": qty, "unit_price": money(price),
         "line_total": money(Decimal(qty) * Decimal(price))}
        for name, qty, price in scenario["items"]
    ]
    subtotal = money(sum(i["line_total"] for i in items))
    tax = money(scenario["tax"])
    return {**scenario, "items": items, "subtotal": subtotal, "tax": tax, "total": subtotal + tax,
            "due": scenario["date"] + timedelta(days=VENDOR_BY_NAME[scenario["vendor"]]["payment_terms_days"])}


def render(page, inv: dict) -> None:
    vendor = VENDOR_BY_NAME[inv["vendor"]]
    right = 540
    text(page, 50, 70, inv["vendor"], 16, "hebo")
    text(page, 50, 88, vendor["registered_address"])
    text(page, 50, 102, f"Tax ID: {vendor['tax_id']}  |  {vendor['contact_reference']}")
    rtext(page, right, 70, "TAX INVOICE", 18, "hebo", (0.15, 0.25, 0.5))

    y = 100
    meta = [("Invoice Number", inv["number"]),
            ("Invoice Date", inv["date"].isoformat()),
            ("Due Date", inv["due"].isoformat()),
            ("PO Number", inv["po"]),
            ("Currency", inv["currency"])]
    for label, value in meta:
        if value:
            text(page, 340, y, f"{label}:", 10, "hebo")
            rtext(page, right, y, value)
            y += 15

    text(page, 50, 160, "Bill To:", 10, "hebo")
    text(page, 50, 174, "Team6 Finance Dept., Accounts Payable")

    cols = [50, 300, 360, 450, right]
    top, row_h = 200, 20
    page.draw_rect(fitz.Rect(cols[0], top, right, top + row_h), color=(0, 0, 0), fill=(0.9, 0.9, 0.95))
    for i, header in enumerate(["Description", "Qty", "Unit Price", "Line Total"]):
        if i == 0:
            text(page, cols[0] + 5, top + 14, header, 10, "hebo")
        else:
            rtext(page, cols[i + 1] - 5, top + 14, header, 10, "hebo")
    y = top + row_h
    for item in inv["items"]:
        page.draw_rect(fitz.Rect(cols[0], y, right, y + row_h), color=(0, 0, 0))
        text(page, cols[0] + 5, y + 14, item["name"])
        rtext(page, cols[2] - 5, y + 14, str(item["qty"]))
        rtext(page, cols[3] - 5, y + 14, fmt_money(item["unit_price"]))
        rtext(page, cols[4] - 5, y + 14, fmt_money(item["line_total"]))
        y += row_h
    for x in cols[1:-1]:
        page.draw_line(fitz.Point(x, top), fitz.Point(x, y), color=(0, 0, 0))

    y += 25
    for label, value, bold in [("Subtotal", inv["subtotal"], False),
                               ("Tax", inv["tax"], False),
                               ("Total", inv["total"], True)]:
        font = "hebo" if bold else "helv"
        text(page, 380, y, label, 10, font)
        rtext(page, right - 5, y, fmt_money(value), 10, font)
        y += 16

    # Payment details: printed from the scenario (may differ from master data)
    account = inv.get("bank") or vendor["bank_account_number"]
    text(page, 50, 720, "Payment details", 9, "hebo")
    text(page, 50, 734, f"Bank Account: {account}", 9)
    text(page, 50, 760, "Thank you for your business.", 9, "helv", (0.4, 0.4, 0.4))


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = []
    for scenario in SCENARIOS:
        inv = build(scenario)
        doc = fitz.open()
        render(doc.new_page(), inv)
        doc.save(OUTPUT_DIR / scenario["file"])
        doc.close()
        manifest.append({
            "file": scenario["file"],
            "vendor": scenario["vendor"],
            "invoice_number": scenario["number"],
            "po_number": scenario["po"],
            "total": fmt_money(inv["total"]),
            "expect": scenario["expect"],
        })
    (OUTPUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Wrote {len(manifest)} invoices to {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
