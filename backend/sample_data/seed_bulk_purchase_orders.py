"""
Create purchase orders (and goods receipts) by READING invoice PDFs.

Every PDF goes through the same pipeline the app uses on upload, so each PO
matches what the app will extract when the PDF is uploaded live:

  1. read text   text layer -> Tesseract OCR -> AI vision when OCR is unreliable
                 (app.services.document_reader.read_document; vision needs VISION_ENABLED=true)
  2. extract     AI field extraction (agent.agent.your_ai_agent)
  3. vendor      deterministic lookups, then the vendor-matching agent
                 (agent.vendor_match.resolve_vendor) - vendors are never created here
  4. insert      PO with the invoice's lines, quantities, prices, tax and currency,
                 status "open"; add --with-grn to also record a full goods receipt

Usage (from the backend/ folder, after `python init_db.py`):
    python sample_data/seed_bulk_purchase_orders.py                     # every PDF in sample_data/pdfs/bulk
    python sample_data/seed_bulk_purchase_orders.py path/to/a.pdf dir/  # specific files / folders
    python sample_data/seed_bulk_purchase_orders.py --dry-run           # read + show, write nothing
    python sample_data/seed_bulk_purchase_orders.py --with-grn          # also receive everything (PO -> received)
    python sample_data/seed_bulk_purchase_orders.py --check             # compare with manifest.json

PO number: the PO printed on the invoice if there is one, otherwise
"PO-<invoice number>" (BRI-1918 -> PO-BRI-1918), or "PO-<file name>" when no
invoice number could be read. A PO number that already exists is skipped, so
re-running is safe and duplicate invoices do not get a second PO.

Dates: ordered 14 days and received 4 days before the invoice date (today is
used when the date is missing or in the future).

PDFs are processed one at a time to stay under the AI provider's rate limit;
429s are retried by the AI client.
"""
import argparse
import json
import re
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from agent.agent import your_ai_agent  # noqa: E402
from agent.client import AIAgentError  # noqa: E402
from agent.vendor_match import gather_facts, resolve_vendor  # noqa: E402
from agent.vendor_match.lookups import company_key  # noqa: E402
from agent.vision import vision_reader  # noqa: E402
from app.db.database import get_connection_db  # noqa: E402
from app.services.document_reader import DocumentReadError, read_document  # noqa: E402
from app.services.procurement import money, refresh_po_status  # noqa: E402

DEFAULT_DIR = Path(__file__).parent / "pdfs" / "bulk"
ORDER_LEAD_DAYS = 14
RECEIVED_LEAD_DAYS = 4


class Skip(Exception):
    """A PDF that cannot become a PO; the message says why."""


# ------------------------------------------------------------------
# Reading
# ------------------------------------------------------------------
def collect_pdfs(paths: list[str]) -> list[Path]:
    if not paths:
        paths = [str(DEFAULT_DIR)]
    files = []
    for p in map(Path, paths):
        if p.is_dir():
            files.extend(sorted(p.glob("*.pdf")))
        elif p.suffix.lower() == ".pdf" and p.exists():
            files.append(p)
        else:
            print(f"ignored {p}: not a PDF or folder")
    return files


def read_invoice(pdf: Path) -> tuple[dict, str]:
    """Returns (AI extraction, text source). Raises Skip."""
    try:
        document = read_document(pdf.read_bytes(), vision=vision_reader())
    except DocumentReadError as e:
        raise Skip(f"unreadable PDF: {e}") from None
    if not document.text:
        raise Skip("no readable text (text layer, OCR and vision all failed)")
    try:
        extraction = your_ai_agent(document.text)
    except AIAgentError as e:
        raise Skip(f"AI extraction failed: {e}") from None
    extraction["_text"] = document.text
    return extraction, document.source


def find_vendor(cursor, extraction: dict) -> tuple[int, str, str]:
    """Returns (vendor_id, vendor_name, how). Raises Skip when no vendor is certain."""
    facts = gather_facts(extraction["_text"], extraction)
    result = resolve_vendor(cursor, facts, extraction)
    if result["status"] == "ready" and result["vendor_id"]:
        cursor.execute("SELECT vendor_name FROM vendors WHERE vendor_id = %s", (result["vendor_id"],))
        return result["vendor_id"], cursor.fetchone()[0], f"{result['method']} {result['confidence']}"

    # Receipts often print only the company name, which the app (rightly)
    # leaves for the clerk to confirm. For seeding demo POs, accept it when
    # exactly one vendor-master name is identical and nothing conflicts.
    name = (extraction.get("vendor") or {}).get("name") or ""
    identical = [c for c in result["candidates"]
                 if c.get("active") and company_key(c["vendor_name"]) == company_key(name)]
    if name and len(identical) == 1 and not result["warnings"]:
        return identical[0]["vendor_id"], identical[0]["vendor_name"], "identical name"
    raise Skip(f"vendor '{name or 'unknown seller'}' not matched to the vendor master; add the vendor first")


def build_order(pdf: Path, extraction: dict) -> dict:
    """PO definition from an extraction. Raises Skip."""
    items = []
    for item in extraction.get("items") or []:
        qty, price = item.get("quantity"), item.get("unit_price")
        if not qty or price is None:
            continue
        qty = Decimal(str(qty))
        if qty == qty.to_integral_value():
            qty = qty.quantize(Decimal(1))
        stated = item.get("line_total")
        items.append([item["item_name"], qty, money(price),
                      money(stated) if stated is not None else None])
    if not items:
        raise Skip("no line items with a quantity and unit price could be read")

    # Blank unit cost on the invoice: the model copies the line amount into
    # unit_price. Detect it (price == line total, or the subtotal only adds up
    # when this price is taken as the line amount) and divide by quantity.
    subtotal = money(extraction["subtotal"]) if extraction.get("subtotal") is not None else None
    for row in items:
        qty, price, stated = row[1:]
        if qty <= 1:
            continue
        if stated is not None and price == stated:
            row[2] = money(price / qty)
        elif stated is None and subtotal is not None:
            others = sum(money(o[1] * o[2]) for o in items if o is not row)
            if abs(others + price - subtotal) <= Decimal("0.05") < abs(others + money(qty * price) - subtotal):
                row[2] = money(price / qty)

    lines = [(n, name, qty, price, money(qty * price))
             for n, (name, qty, price, *_) in enumerate(items, start=1)]
    po_subtotal = money(sum(line[4] for line in lines))

    invoice_number = extraction.get("invoice_number")
    if extraction.get("po_number"):
        po_number = extraction["po_number"].strip()
    elif invoice_number:
        po_number = "PO-" + invoice_number
    else:
        po_number = "PO-" + pdf.stem
    po_number = re.sub(r"\s+", "-", po_number)[:50]
    grn_number = ("GRN-" + po_number.removeprefix("PO-"))[:50]

    today = date.today()
    try:
        invoice_date = date.fromisoformat(extraction.get("invoice_date") or "")
    except ValueError:
        invoice_date = today
    invoice_date = min(invoice_date, today)

    return {
        "file": pdf.name,
        "invoice_number": invoice_number,
        "po_number": po_number,
        "grn_number": grn_number,
        "currency": extraction.get("currency") or "INR",
        "order_date": invoice_date - timedelta(days=ORDER_LEAD_DAYS),
        "received": invoice_date - timedelta(days=RECEIVED_LEAD_DAYS),
        "tax": po_tax(extraction, po_subtotal),
        "lines": lines,
    }


def po_tax(extraction: dict, subtotal: Decimal) -> Decimal:
    """Tax from the printed rate(s) ("GST 12%") so a mis-added tax amount on
    the invoice does not end up on the PO; the printed amount otherwise."""
    taxes = [a for a in extraction.get("adjustments") or [] if a.get("kind") == "tax"]
    rates = [re.search(r"(\d+(?:\.\d+)?)\s*%", t["label"]) for t in taxes]
    if taxes and all(rates):
        return money(sum(subtotal * Decimal(r.group(1)) / 100 for r in rates))
    match = re.search(r"(?:tax|gst|vat)\D{0,10}?(\d+(?:\.\d+)?)\s*%", extraction["_text"], re.I)
    if match:
        return money(subtotal * Decimal(match.group(1)) / 100)
    return money(extraction.get("tax_amount") or 0)


# ------------------------------------------------------------------
# Writing
# ------------------------------------------------------------------
def po_exists(cursor, po_number: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM purchase_orders "
        "WHERE upper(regexp_replace(po_number, '[^A-Za-z0-9]', '', 'g')) = "
        "upper(regexp_replace(%s, '[^A-Za-z0-9]', '', 'g'))",
        (po_number,),
    )
    return cursor.fetchone() is not None


def insert_order(cursor, po: dict, vendor_id: int, with_grn: bool) -> None:
    subtotal = money(sum(line[4] for line in po["lines"]))
    cursor.execute(
        """
        INSERT INTO purchase_orders (
            po_number, vendor_id, order_date, expected_delivery_date, currency,
            subtotal, tax_amount, total_amount, notes, created_by_role
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'seed')
        RETURNING po_id
        """,
        (po["po_number"], vendor_id, po["order_date"], po["received"], po["currency"],
         subtotal, po["tax"], subtotal + po["tax"],
         f"Demo PO read from {po['file']} (invoice {po['invoice_number'] or 'without number'})"),
    )
    po_id = cursor.fetchone()[0]

    item_ids = {}
    for line_no, name, qty, price, total in po["lines"]:
        cursor.execute(
            """
            INSERT INTO purchase_order_items (po_id, line_no, item_name, quantity, unit_price, line_total)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING po_item_id
            """,
            (po_id, line_no, name, qty, price, total),
        )
        item_ids[line_no] = cursor.fetchone()[0]

    if not with_grn:
        return
    cursor.execute(
        """
        INSERT INTO goods_received_notes (grn_number, po_id, received_date, received_by, created_by_role)
        VALUES (%s, %s, %s, %s, 'seed')
        ON CONFLICT (grn_number) DO NOTHING
        RETURNING grn_id
        """,
        (po["grn_number"], po_id, po["received"], "Stores - demo"),
    )
    row = cursor.fetchone()
    if row:
        for line in po["lines"]:
            cursor.execute(
                "INSERT INTO grn_items (grn_id, po_item_id, quantity_received, quantity_rejected) "
                "VALUES (%s, %s, %s, 0)",
                (row[0], item_ids[line[0]], line[2]),
            )
    refresh_po_status(cursor, po_id)


# ------------------------------------------------------------------
# Optional accuracy check against the generator's manifest
# ------------------------------------------------------------------
def load_manifest(pdfs: list[Path]) -> dict[str, dict]:
    expected = {}
    for folder in {p.parent for p in pdfs}:
        manifest = folder / "manifest.json"
        if manifest.exists():
            for entry in json.loads(manifest.read_text(encoding="utf-8")):
                if isinstance(entry.get("expected"), dict):
                    expected[str(folder / entry["file"])] = entry["expected"]
    return expected


def compare(po: dict, vendor: str, exp: dict) -> list[str]:
    diffs = []
    if exp.get("vendor") and exp["vendor"] != vendor:
        diffs.append(f"vendor {vendor} vs {exp['vendor']}")
    if exp.get("invoice_number") and exp["invoice_number"] != po["invoice_number"]:
        diffs.append(f"invoice no {po['invoice_number']} vs {exp['invoice_number']}")
    want = sorted((i["item_name"], Decimal(str(i["quantity"])), money(i["unit_price"])) for i in exp.get("items", []))
    got = sorted(line[1:4] for line in po["lines"])
    if want != got:
        diffs.append(f"lines {[(n, str(q), str(p)) for n, q, p in got]} vs {[(n, str(q), str(p)) for n, q, p in want]}")
    if exp.get("tax") is not None and money(exp["tax"]) != po["tax"]:
        diffs.append(f"tax {po['tax']} vs {exp['tax']}")
    return diffs


# ------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", help="PDF files or folders (default: sample_data/pdfs/bulk)")
    parser.add_argument("--with-grn", action="store_true", help="also record a GRN receiving everything")
    parser.add_argument("--dry-run", action="store_true", help="read the PDFs and print the POs, write nothing")
    parser.add_argument("--check", action="store_true", help="compare what was read with manifest.json, if present")
    args = parser.parse_args()

    pdfs = collect_pdfs(args.paths)
    if not pdfs:
        print("No PDFs found.")
        return
    expected = load_manifest(pdfs) if args.check else {}

    counts = {"created": 0, "exists": 0, "skipped": 0, "mismatch": 0}
    conn = get_connection_db()
    try:
        for n, pdf in enumerate(pdfs, start=1):
            prefix = f"[{n}/{len(pdfs)}] {pdf.name:<36}"
            try:
                extraction, source = read_invoice(pdf)
                po = build_order(pdf, extraction)
                with conn.cursor() as cursor:
                    vendor_id, vendor_name, how = find_vendor(cursor, extraction)
                    if po_exists(cursor, po["po_number"]):
                        counts["exists"] += 1
                        print(f"{prefix} {po['po_number']} already exists, skipped")
                        conn.rollback()
                        continue
                    if not args.dry_run:
                        insert_order(cursor, po, vendor_id, with_grn=args.with_grn)
                if args.dry_run:
                    conn.rollback()
                else:
                    conn.commit()
                counts["created"] += 1
                total = money(sum(line[4] for line in po["lines"])) + po["tax"]
                verb = "would create" if args.dry_run else "created"
                print(f"{prefix} {verb} {po['po_number']:<16} {vendor_name:<24} "
                      f"{po['currency']} {total:>11}  {len(po['lines'])} line(s)  [text: {source}, vendor: {how}]")

                exp = expected.get(str(pdf))
                if exp:
                    diffs = compare(po, vendor_name, exp)
                    if diffs:
                        counts["mismatch"] += 1
                        print(f"{'':<{len(prefix)}}   CHECK: differs from manifest: {'; '.join(diffs)}")
            except Skip as e:
                conn.rollback()
                counts["skipped"] += 1
                print(f"{prefix} skipped: {e}")
            except Exception as e:
                conn.rollback()
                counts["skipped"] += 1
                print(f"{prefix} skipped: unexpected {type(e).__name__}: {e}")
    finally:
        conn.close()

    created = "would be created" if args.dry_run else ("created" + (" with a full GRN" if args.with_grn else " (status open, no GRN)"))
    print(f"\n{counts['created']} PO(s) {created}, {counts['exists']} already existed, {counts['skipped']} skipped.")
    if args.check:
        print(f"{counts['mismatch']} read differently from the manifest (see CHECK lines).")


if __name__ == "__main__":
    main()
