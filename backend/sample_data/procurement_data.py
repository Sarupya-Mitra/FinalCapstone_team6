"""
Single source of truth for the fictional procurement demo data.

Used by:
  * sample_data/seed_procurement.py          -> vendors master data, POs, GRNs (raw SQL)
  * sample_data/create_procurement_samples.py -> matching invoice PDFs to upload

Each SCENARIO is one invoice PDF that exercises a PO / GRN / vendor check
implemented in Phase 2. All companies, numbers and bank accounts are fictional.
"""
from datetime import date

# ---------------------------------------------------------------------------
# Vendor master data (names match create_sample_invoices.py VENDORS)
# ---------------------------------------------------------------------------
VENDORS = [
    {
        "vendor_name": "Acme Office Supplies", "contact_reference": "ap@acme-office.example",
        "tax_id": "ACME-TX-1001", "email_domain": "acme-office.example", "phone": "+91-44-4000-1001",
        "registered_address": "12 Anna Salai, Chennai 600002", "payment_terms_days": 30,
        "bank_account_number": "500100200301", "verification_status": "verified",
    },
    {
        "vendor_name": "Nimbus Cloud Services", "contact_reference": "billing@nimbus-cloud.example",
        "tax_id": "NCS-TX-2002", "email_domain": "nimbus-cloud.example", "phone": "+91-40-4000-2002",
        "registered_address": "Plot 7, HITEC City, Hyderabad 500081", "payment_terms_days": 15,
        "bank_account_number": "600200300402", "verification_status": "verified",
    },
    {
        "vendor_name": "BlueRiver Logistics", "contact_reference": "accounts@blueriver.example",
        "tax_id": "BRL-TX-3003", "email_domain": "blueriver.example", "phone": "+91-33-4000-3003",
        "registered_address": "44 Strand Road, Kolkata 700001", "payment_terms_days": 45,
        "bank_account_number": "700300400503", "verification_status": "verified",
    },
    {
        "vendor_name": "ABC Technologies", "contact_reference": "accounts@abc.example",
        "tax_id": "ABC-TX-0101", "email_domain": "abc.example", "phone": "+91-80-4000-0101",
        "registered_address": "88 MG Road, Bengaluru 560001", "payment_terms_days": 30,
        "bank_account_number": "100200300104", "verification_status": "verified",
    },
    {
        "vendor_name": "Bright Office Supplies", "contact_reference": "billing@bright.example",
        "tax_id": "BRI-TX-0301", "email_domain": "bright.example", "phone": "+91-20-4000-0301",
        "registered_address": "5 FC Road, Pune 411004", "payment_terms_days": 30,
        "bank_account_number": "200300400205", "verification_status": "verified",
    },
    {
        "vendor_name": "Metro Logistics", "contact_reference": "finance@metro.example",
        "tax_id": "MET-TX-0500", "email_domain": "metro.example", "phone": "+91-22-4000-0500",
        "registered_address": "21 Marine Drive, Mumbai 400020", "payment_terms_days": 30,
        "bank_account_number": "300400500306", "verification_status": "verified",
    },
    {
        # Deliberately NOT verified: invoices from it should be flagged
        "vendor_name": "Greenleaf Catering", "contact_reference": "accounts@greenleaf.example",
        "tax_id": "GLC-TX-4004", "email_domain": "greenleaf.example", "phone": "+91-11-4000-4004",
        "registered_address": "3 Janpath, New Delhi 110001", "payment_terms_days": 7,
        "bank_account_number": "400500600407", "verification_status": "unverified",
    },
]

# ---------------------------------------------------------------------------
# Purchase orders. items: (item_name, quantity, unit_price)
# grns: list of {number, date, by, lines: [(line_no, received, rejected)]}
# ---------------------------------------------------------------------------
PURCHASE_ORDERS = [
    {   # Matches the already-seeded approved invoice INV-1001 ("Matches PO-7781")
        "po_number": "PO-7781", "vendor": "Acme Office Supplies", "order_date": date(2026, 9, 20),
        "expected": date(2026, 9, 30), "currency": "USD", "tax": "16.50",
        "items": [("A4 Copy Paper (box)", 10, "4.50"), ("Black Toner Cartridge", 2, "60.00")],
        "grns": [{"number": "GRN-7781-1", "date": date(2026, 9, 29), "by": "Stores - Chennai",
                  "lines": [(1, 10, 0), (2, 2, 0)]}],
        "link_invoice_number": "INV-1001",
    },
    {
        "po_number": "PO-2026-0101", "vendor": "ABC Technologies", "order_date": date(2026, 11, 2),
        "expected": date(2026, 11, 12), "currency": "INR", "tax": "0.00",
        "items": [("Keyboard", 2, "1000.00"), ("Mouse", 3, "500.00")],
        "grns": [{"number": "GRN-2026-0101", "date": date(2026, 11, 10), "by": "Stores - Bengaluru",
                  "lines": [(1, 2, 0), (2, 3, 0)]}],
    },
    {
        "po_number": "PO-2026-0102", "vendor": "Bright Office Supplies", "order_date": date(2026, 11, 3),
        "expected": date(2026, 11, 13), "currency": "INR", "tax": "1800.00",
        "items": [("Paper Ream", 20, "300.00"), ("Printer Ink", 5, "1200.00")],
        "grns": [{"number": "GRN-2026-0102", "date": date(2026, 11, 11), "by": "Stores - Pune",
                  "lines": [(1, 20, 0), (2, 5, 0)]}],
    },
    {
        "po_number": "PO-2026-0103", "vendor": "Metro Logistics", "order_date": date(2026, 11, 4),
        "expected": date(2026, 11, 14), "currency": "INR", "tax": "1440.00",
        "items": [("Express Courier", 10, "800.00")],
        "grns": [{"number": "GRN-2026-0103", "date": date(2026, 11, 12), "by": "Mailroom - Mumbai",
                  "lines": [(1, 10, 0)]}],
    },
    {   # Only 3 of 5 monitors delivered so far
        "po_number": "PO-2026-0104", "vendor": "ABC Technologies", "order_date": date(2026, 11, 5),
        "expected": date(2026, 11, 15), "currency": "INR", "tax": "10800.00",
        "items": [("Monitor", 5, "12000.00")],
        "grns": [{"number": "GRN-2026-0104", "date": date(2026, 11, 14), "by": "Stores - Bengaluru",
                  "lines": [(1, 3, 0)]}],
    },
    {   # 4 chairs delivered, 1 rejected as damaged
        "po_number": "PO-2026-0105", "vendor": "Acme Office Supplies", "order_date": date(2026, 11, 6),
        "expected": date(2026, 11, 16), "currency": "INR", "tax": "6840.00",
        "items": [("Ergonomic Chair", 4, "9500.00")],
        "grns": [{"number": "GRN-2026-0105", "date": date(2026, 11, 15), "by": "Facilities - Chennai",
                  "lines": [(1, 4, 1)]}],
    },
    {
        "po_number": "PO-2026-0108", "vendor": "Nimbus Cloud Services", "order_date": date(2026, 11, 1),
        "expected": date(2026, 11, 1), "currency": "INR", "tax": "1440.00",
        "items": [("Support Plan", 1, "8000.00")],
        "grns": [{"number": "GRN-2026-0108", "date": date(2026, 11, 2), "by": "IT Service Desk",
                  "lines": [(1, 1, 0)]}],
    },
    {
        "po_number": "PO-2026-0109", "vendor": "Greenleaf Catering", "order_date": date(2026, 11, 7),
        "expected": date(2026, 11, 18), "currency": "INR", "tax": "1000.00",
        "items": [("Lunch Buffet (per plate)", 50, "400.00")],
        "grns": [{"number": "GRN-2026-0109", "date": date(2026, 11, 18), "by": "Admin - Delhi",
                  "lines": [(1, 50, 0)]}],
    },
    {   # Ordered but nothing received yet
        "po_number": "PO-2026-0112", "vendor": "BlueRiver Logistics", "order_date": date(2026, 11, 8),
        "expected": date(2026, 11, 28), "currency": "INR", "tax": "1800.00",
        "items": [("Freight Charges", 2, "5000.00")],
        "grns": [],
    },
]

# ---------------------------------------------------------------------------
# Invoice PDFs to upload during demos (one per check scenario).
# items: (item_name, quantity, unit_price); totals are computed unless overridden.
# ---------------------------------------------------------------------------
SCENARIOS = [
    {"file": "p01_po_match_ok_abc.pdf", "vendor": "ABC Technologies", "number": "ABC-201",
     "date": date(2026, 11, 11), "po": "PO-2026-0101", "currency": "INR", "tax": "0.00",
     "items": [("Keyboard", 2, "1000.00"), ("Mouse", 3, "500.00")],
     "expect": "Invoice, PO and GRN agree: three-way match passes."},
    {"file": "p02_price_mismatch_bright.pdf", "vendor": "Bright Office Supplies", "number": "BRI-301",
     "date": date(2026, 11, 12), "po": "PO-2026-0102", "currency": "INR", "tax": "1980.00",
     "items": [("Paper Ream", 20, "300.00"), ("Printer Ink", 5, "1350.00")],
     "expect": "Printer Ink billed at 1350.00 vs PO price 1200.00 (+12.5%): PO price match fails."},
    {"file": "p03_qty_over_po_metro.pdf", "vendor": "Metro Logistics", "number": "MET-501",
     "date": date(2026, 11, 13), "po": "PO-2026-0103", "currency": "INR", "tax": "1728.00",
     "items": [("Express Courier", 12, "800.00")],
     "expect": "12 billed vs 10 ordered and 10 received: quantity match fails."},
    {"file": "p04_short_delivery_abc.pdf", "vendor": "ABC Technologies", "number": "ABC-202",
     "date": date(2026, 11, 15), "po": "PO-2026-0104", "currency": "INR", "tax": "10800.00",
     "items": [("Monitor", 5, "12000.00")],
     "expect": "5 billed, matches PO, but only 3 received: three-way match fails."},
    {"file": "p05_rejected_goods_acme.pdf", "vendor": "Acme Office Supplies", "number": "INV-1101",
     "date": date(2026, 11, 16), "po": "PO-2026-0105", "currency": "INR", "tax": "6840.00",
     "items": [("Ergonomic Chair", 4, "9500.00")],
     "expect": "4 billed, 4 received but 1 rejected (3 accepted): three-way match fails."},
    {"file": "p06_no_po_bright.pdf", "vendor": "Bright Office Supplies", "number": "BRI-302",
     "date": date(2026, 11, 18), "po": None, "currency": "INR", "tax": "2160.00",
     "items": [("Stapler", 30, "400.00")],
     "expect": "No PO referenced: flagged by the PO policy."},
    {"file": "p07_po_of_other_vendor_metro.pdf", "vendor": "Metro Logistics", "number": "MET-502",
     "date": date(2026, 11, 19), "po": "PO-2026-0101", "currency": "INR", "tax": "0.00",
     "items": [("Delivery", 5, "700.00")],
     "expect": "References ABC's PO-2026-0101: the PO is not linked and is flagged."},
    {"file": "p08_bank_mismatch_nimbus.pdf", "vendor": "Nimbus Cloud Services", "number": "NCS-4001",
     "date": date(2026, 11, 3), "po": "PO-2026-0108", "currency": "INR", "tax": "1440.00",
     "items": [("Support Plan", 1, "8000.00")], "bank": "9988 7766 5544",
     "expect": "Bank account printed differs from the vendor master: vendor verification fails."},
    {"file": "p09_unverified_vendor_greenleaf.pdf", "vendor": "Greenleaf Catering", "number": "GLC-701",
     "date": date(2026, 11, 19), "po": "PO-2026-0109", "currency": "INR", "tax": "1000.00",
     "items": [("Lunch Buffet (per plate)", 50, "400.00")],
     "expect": "Matches PO and GRN, but the vendor is unverified: vendor verification warns."},
    {"file": "p10_semantic_duplicate_abc.pdf", "vendor": "ABC Technologies", "number": "ABC/201-A",
     "date": date(2026, 11, 13), "po": "PO-2026-0101", "currency": "INR", "tax": "0.00",
     "items": [("Keyboards", 2, "1000.00"), ("Mouse", 3, "500.00")],
     "expect": "Upload after p01: same vendor, amounts and items with a different number: semantic duplicate."},
    {"file": "p11_not_received_blueriver.pdf", "vendor": "BlueRiver Logistics", "number": "BRL-801",
     "date": date(2026, 11, 20), "po": "PO-2026-0112", "currency": "INR", "tax": "1800.00",
     "items": [("Freight Charges", 2, "5000.00")],
     "expect": "Billed before any goods receipt: three-way match fails (nothing received)."},
]
