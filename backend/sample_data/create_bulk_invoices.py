"""Generate a bulk batch of fictional invoice PDFs: half valid, half with discrepancies.

Every invoice gets a random vendor, invoice number, invoice date, 1-5 line items
(quantity + unit cost) and tax rate, and is drawn in one of four layouts
(classic, table, modern, receipt) from create_sample_invoices.py.

Invalid invoices carry exactly ONE of these discrepancies:

  missing_field   vendor_name | invoice_number | invoice_date | line_items |
                  quantity | unit_cost | tax_rate | total
  miscalculation  line_total (qty x unit cost != line total) |
                  subtotal   (sum of line totals != subtotal) |
                  tax_amount (subtotal x tax rate != tax)     |
                  grand_total (subtotal + tax != total)
  duplicate       exact_resubmission (identical copy of an earlier invoice) |
                  same_number_new_content (earlier vendor + invoice no., new date/items)
  invalid_date    impossible / malformed date, due date before invoice date, future date

Duplicates always point at an earlier VALID invoice in the same batch, so the
original is counted as valid and only the later copy as invalid.

Output (default sample_data/pdfs/bulk/):
  invoice_001.pdf ... invoice_100.pdf   neutral names so the file name gives nothing away
  manifest.json                         ground truth for every file (status, discrepancy,
                                        what was changed, layout, correct values)

Run (from backend/):
  python sample_data/create_bulk_invoices.py                 # 100 invoices, 50 valid
  python sample_data/create_bulk_invoices.py --seed 7        # reproducible batch
  python sample_data/create_bulk_invoices.py --count 40 --valid-ratio 0.25
  python sample_data/create_bulk_invoices.py --labelled-names  # invoice_001_valid.pdf, ...

All vendors and data are fictional. No real banking information.
"""

import argparse
import copy
import json
import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sample_data.create_sample_invoices import (  # noqa: E402
    LAYOUTS, RENDERERS, VENDORS, apply_invalid_date, build_valid_invoice,
    expected_values, fitz, fmt_money, money, nudge,
)

OUTPUT_DIR = Path(__file__).parent / "pdfs" / "bulk"

# Greenleaf Catering is "unverified" in the vendor master data (procurement_data.py),
# so its invoices would be flagged regardless of content. Keep the batch to
# verified vendors so "valid" really means valid.
BULK_VENDORS = [v for v in VENDORS if v["name"] != "Greenleaf Catering"]

# Share of the INVALID invoices given to each discrepancy category.
CATEGORY_WEIGHTS = {
    "missing_field": 0.32,
    "miscalculation": 0.32,
    "duplicate": 0.24,
    "invalid_date": 0.12,
}
MISSING_FIELDS = ["vendor_name", "invoice_number", "invoice_date", "line_items",
                  "quantity", "unit_cost", "tax_rate", "total"]
MISCALCULATIONS = ["line_total", "subtotal", "tax_amount", "grand_total"]
DUPLICATE_KINDS = ["exact_resubmission", "same_number_new_content"]


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #
def split_counts(total, weights):
    """Split `total` across `weights` (largest-remainder rounding, sums exactly)."""
    raw = {k: total * w for k, w in weights.items()}
    counts = {k: int(v) for k, v in raw.items()}
    leftover = total - sum(counts.values())
    for k in sorted(raw, key=lambda k: raw[k] - counts[k], reverse=True)[:leftover]:
        counts[k] += 1
    return counts


def build_plan(rng, count, valid_ratio):
    n_valid = round(count * valid_ratio)
    n_invalid = count - n_valid
    plan = ["valid"] * n_valid
    for category, n in split_counts(n_invalid, CATEGORY_WEIGHTS).items():
        plan += [category] * n
    if n_valid == 0:  # duplicates need a valid original to copy
        plan = [c if c != "duplicate" else "missing_field" for c in plan]
    rng.shuffle(plan)
    # A duplicate can only appear after at least one valid invoice exists.
    first_valid = plan.index("valid") if "valid" in plan else len(plan)
    early_dups = [i for i in range(first_valid) if plan[i] == "duplicate"]
    if early_dups:
        valid = plan.pop(first_valid)
        plan.insert(early_dups[0], valid)
    return plan


# --------------------------------------------------------------------------- #
# Discrepancies (each changes exactly one thing)
# --------------------------------------------------------------------------- #
def recompute_totals(inv):
    inv["subtotal"] = money(sum(i["line_total"] for i in inv["items"]))
    inv["tax"] = money(inv["subtotal"] * inv["tax_rate"] / 100)
    inv["total"] = inv["subtotal"] + inv["tax"]


def apply_missing(rng, inv):
    field = rng.choice(MISSING_FIELDS)
    if field == "vendor_name":
        inv["vendor"] = dict(inv["vendor"], name="")
        return field, "vendor name is not printed on the invoice"
    if field == "invoice_number":
        inv["invoice_number"] = None
        return field, "invoice number is missing"
    if field == "invoice_date":
        inv["invoice_date"] = None
        return field, "invoice date is missing"
    if field == "line_items":
        inv["items"] = []
        return field, "no line items listed (totals still printed)"
    if field in ("quantity", "unit_cost"):
        item = rng.choice(inv["items"])
        item["qty" if field == "quantity" else "unit_price"] = None
        return field, f"{field.replace('_', ' ')} is blank for line item '{item['name']}'"
    if field == "tax_rate":
        inv["tax_rate"] = None
        return field, f"tax rate not stated (tax amount {fmt_money(inv['tax'])} is printed)"
    inv["total"] = None
    return field, "grand total is missing"


def apply_miscalculation(rng, inv):
    kind = rng.choice(MISCALCULATIONS)
    if kind == "line_total":
        item = rng.choice(inv["items"])
        correct = item["line_total"]
        item["line_total"] = nudge(rng, correct)
        recompute_totals(inv)  # keep everything downstream consistent with the printed lines
        return kind, (f"'{item['name']}': {item['qty']} x {fmt_money(item['unit_price'])} = "
                      f"{fmt_money(correct)}, but line total says {fmt_money(item['line_total'])}")
    if kind == "subtotal":
        correct = inv["subtotal"]
        inv["subtotal"] = nudge(rng, correct)
        return kind, (f"line totals add up to {fmt_money(correct)}, "
                      f"but subtotal says {fmt_money(inv['subtotal'])}")
    if kind == "tax_amount":
        correct = inv["tax"]
        inv["tax"] = nudge(rng, correct)
        inv["total"] = inv["subtotal"] + inv["tax"]
        return kind, (f"{inv['tax_rate']}% of {fmt_money(inv['subtotal'])} is {fmt_money(correct)}, "
                      f"but tax says {fmt_money(inv['tax'])}")
    correct = inv["total"]
    inv["total"] = nudge(rng, correct)
    return kind, (f"subtotal + tax = {fmt_money(correct)}, "
                  f"but total says {fmt_money(inv['total'])}")


def date_subtype(detail):
    """Name the invalid-date case from the description apply_invalid_date returns."""
    for marker, name in [("does not exist", "impossible_day"), ("invalid month", "invalid_month"),
                         ("malformed", "malformed"), ("before invoice date", "due_before_invoice"),
                         ("in the future", "future_date")]:
        if marker in detail:
            return name
    return "other"


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #
def write_pdf(path, inv, layout):
    doc = fitz.open()
    page = doc.new_page()
    RENDERERS[layout](page, inv)
    doc.set_metadata({"title": f"Invoice {inv['invoice_number'] or ''}".strip(),
                      "author": inv["vendor"]["name"], "subject": "Fictional test invoice"})
    doc.save(path)
    doc.close()


def generate(output, count, valid_ratio, rng, labelled_names):
    output.mkdir(parents=True, exist_ok=True)
    for old in output.glob("invoice_*.pdf"):
        old.unlink()

    counters = {v["prefix"]: rng.randint(1000, 8000) for v in BULK_VENDORS}
    originals = []  # (filename, invoice, layout) of valid invoices, for duplicates
    manifest = []
    width = max(3, len(str(count)))

    for idx, category in enumerate(build_plan(rng, count, valid_ratio), start=1):
        subtype, detail, duplicate_of = None, None, None

        if category == "duplicate":
            src_file, src_inv, src_layout = rng.choice(originals)
            subtype = rng.choice(DUPLICATE_KINDS)
            duplicate_of = src_file
            if subtype == "exact_resubmission":
                inv, layout = copy.deepcopy(src_inv), src_layout
                detail = f"identical copy of {src_file} ({inv['invoice_number']})"
            else:
                inv = build_valid_invoice(rng, src_inv["vendor"], src_inv["invoice_number"])
                layout = rng.choice(LAYOUTS)
                detail = (f"reuses {src_inv['vendor']['name']} invoice number "
                          f"{src_inv['invoice_number']} from {src_file} with different date/items")
            expected = expected_values(inv)
        else:
            vendor = rng.choice(BULK_VENDORS)
            counters[vendor["prefix"]] += rng.randint(1, 9)
            inv = build_valid_invoice(rng, vendor, f"{vendor['prefix']}-{counters[vendor['prefix']]}")
            layout = rng.choice(LAYOUTS)
            expected = expected_values(inv)
            if category == "missing_field":
                subtype, detail = apply_missing(rng, inv)
            elif category == "miscalculation":
                subtype, detail = apply_miscalculation(rng, inv)
            elif category == "invalid_date":
                detail = apply_invalid_date(rng, inv)
                subtype = date_subtype(detail)
            else:
                detail = "all required fields present and arithmetic correct"

        status = "valid" if category == "valid" else "invalid"
        suffix = "" if not labelled_names else f"_{category if status == 'invalid' else 'valid'}"
        filename = f"invoice_{idx:0{width}d}{suffix}.pdf"
        write_pdf(output / filename, inv, layout)
        if status == "valid":
            originals.append((filename, inv, layout))

        manifest.append({
            "file": filename,
            "status": status,
            "discrepancy": None if status == "valid" else category,
            "subtype": subtype,
            "detail": detail,
            "duplicate_of": duplicate_of,
            "layout": layout,
            "vendor": expected["vendor"],
            "invoice_number": expected["invoice_number"],
            "expected": expected,
        })

    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Generate a bulk batch of fictional invoice PDFs.")
    parser.add_argument("--count", type=int, default=100, help="number of invoices (default 100)")
    parser.add_argument("--valid-ratio", type=float, default=0.5,
                        help="share of valid invoices, 0-1 (default 0.5)")
    parser.add_argument("--seed", type=int, default=None, help="random seed for a reproducible batch")
    parser.add_argument("--out", type=Path, default=OUTPUT_DIR, help=f"output folder (default {OUTPUT_DIR})")
    parser.add_argument("--labelled-names", action="store_true",
                        help="put valid/<discrepancy> in file names instead of neutral names")
    args = parser.parse_args()
    if args.count < 1 or not 0 <= args.valid_ratio <= 1:
        parser.error("--count must be >= 1 and --valid-ratio between 0 and 1")

    manifest = generate(args.out, args.count, args.valid_ratio, random.Random(args.seed),
                        args.labelled_names)

    status = Counter(m["status"] for m in manifest)
    kinds = Counter(f"{m['discrepancy']}/{m['subtype']}" if m["subtype"] else m["discrepancy"]
                    for m in manifest if m["status"] == "invalid")
    print(f"Generated {len(manifest)} invoices in {args.out}: "
          f"{status['valid']} valid, {status['invalid']} invalid")
    for kind, n in sorted(kinds.items()):
        print(f"  {kind:<45} {n}")
    print(f"Manifest: {args.out / 'manifest.json'}")


if __name__ == "__main__":
    main()
