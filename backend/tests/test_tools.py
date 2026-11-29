"""Tests for the deterministic agent tools (agent/tools)."""
from datetime import date, timedelta
from decimal import Decimal as D

import pymupdf
import pytest

from agent.tools import runner
from agent.tools.authenticity import check_authenticity, parse_pdf_date
from agent.tools.common import items_overlap, match_items, normalize_item, normalize_number
from agent.tools.documents import parse_document_facts
from agent.tools.duplicates import check_duplicates
from agent.tools.history import detect_anomalies
from agent.tools.matching import match_purchase_order, three_way_match
from agent.tools.risk import calculate_risk_score
from agent.tools.vendor import verify_vendor
from app.services.procurement import hash_bank_account
from tests.conftest import FakeConnection

TODAY = date(2026, 11, 29)


# ---------------------------------------------------------------- builders

def _vendor(**overrides):
    _, digest = hash_bank_account("600200300402")
    vendor = {
        "vendor_id": 2, "vendor_name": "Nimbus Cloud Services", "tax_id": "NCS-TX-2002", "active": True,
        "email_domain": "nimbus-cloud.example", "bank_account_last4": "0402",
        "bank_account_hash": digest, "verification_status": "verified",
    }
    vendor.update(overrides)
    return vendor


def _text(bank="6002 0030 0402", tax="NCS-TX-2002", email="billing@nimbus-cloud.example"):
    return (
        "Nimbus Cloud Services\nPlot 7, HITEC City\n"
        f"Tax ID: {tax}  |  {email}\nInvoice Number:\nNCS-1\nPO Number:\nPO-2026-0108\n"
        f"Payment details\nBank Account: {bank}\n"
    )


def _ctx(text=None, vendor=None, items=None, po=None, **invoice):
    text = _text() if text is None else text
    inv = {
        "invoice_id": 50, "vendor_id": 2, "invoice_number": "NCS-1", "invoice_date": date(2026, 11, 20),
        "due_date": date(2026, 12, 5), "currency": "INR", "total_amount": D("9440.00"),
        "duplicate_of_invoice_id": None, "po_reference": None,
    }
    inv.update(invoice)
    return {
        "invoice": inv,
        "items": items if items is not None else [_item("Support Plan", 1, "8000.00")],
        "vendor": vendor if vendor is not None else _vendor(),
        "po": po,
        "text": text,
        "facts": parse_document_facts(text),
        "pdf_bytes": None,
    }


def _item(name, qty, price):
    return {"item_name": name, "quantity": D(str(qty)), "unit_price": D(price),
            "line_total": D(str(qty)) * D(price)}


def _po(lines, grn_count=1, previously_billed=(), **overrides):
    po = {
        "po_id": 8, "po_number": "PO-2026-0108", "vendor_id": 2, "currency": "INR", "status": "received",
        "grn_count": grn_count, "grns": [{"grn_number": "GRN-1"}] if grn_count else [],
        "previously_billed": list(previously_billed),
        "lines": [
            {"po_item_id": i + 1, "line_no": i + 1, "item_name": name, "quantity_ordered": D(str(ordered)),
             "unit_price": D(price), "quantity_received": D(str(received)), "quantity_rejected": D(str(rejected)),
             "quantity_accepted": D(str(received - rejected))}
            for i, (name, ordered, price, received, rejected) in enumerate(lines)
        ],
    }
    po.update(overrides)
    return po


# ---------------------------------------------------------------- common / documents

def test_normalisation_helpers():
    assert normalize_item("Keyboards (USB)") == "keyboard usb"
    assert normalize_item("Glass") == "glass"  # 'ss' is not a plural
    assert normalize_number("abc/201-a") == "ABC201A"


def test_match_items_pairs_best_names_once():
    pairs, left, right = match_items(
        [{"item_name": "Keyboards"}, {"item_name": "Webcam"}],
        [{"item_name": "Keyboard"}, {"item_name": "Mouse"}],
    )
    assert [(a["item_name"], b["item_name"]) for a, b, _ in pairs] == [("Keyboards", "Keyboard")]
    assert left == [{"item_name": "Webcam"}] and right == [{"item_name": "Mouse"}]


def test_items_overlap_needs_same_quantity():
    a = [{"item_name": "Mouse", "quantity": 3}, {"item_name": "Keyboard", "quantity": 2}]
    assert items_overlap(a, [{"item_name": "Mice", "quantity": 3}, {"item_name": "Keyboards", "quantity": 2}]) == 0.5
    assert items_overlap(a, [{"item_name": "Mouse", "quantity": 3}, {"item_name": "Keyboards", "quantity": 2}]) == 1.0


def test_document_facts_read_label_and_next_line_values():
    facts = parse_document_facts(_text() + "IBAN\nDE89370400440532013000\n")
    assert facts["bank_accounts"] == ["600200300402", "DE89370400440532013000"]
    assert facts["tax_ids"] == ["NCS-TX-2002"]
    assert facts["email_domains"] == ["nimbus-cloud.example"]
    assert facts["po_references"] == ["PO-2026-0108"]


def test_document_facts_ignore_numbers_outside_bank_lines():
    facts = parse_document_facts("Invoice Number: 123456789\nTotal: 9440.00\nPhone: 040 4000 2002")
    assert facts["bank_accounts"] == []


# ---------------------------------------------------------------- verify_vendor

def test_vendor_with_matching_document_passes():
    check = verify_vendor(_ctx())
    assert check.result == "pass", check.details


def test_bank_account_mismatch_fails_with_critical_flag():
    check = verify_vendor(_ctx(text=_text(bank="9988 7766 5544")))
    assert check.result == "fail"
    assert "bank_account_mismatch" in check.flags
    assert "••••5544" in check.details and "••••0402" in check.details
    assert "998877665544" not in str(check.evidence)  # never the full number


@pytest.mark.parametrize("vendor, result, flag", [
    (_vendor(verification_status="suspended"), "fail", "vendor_suspended"),
    (_vendor(active=False), "fail", None),
    (_vendor(verification_status="unverified"), "warning", None),
])
def test_vendor_master_status(vendor, result, flag):
    check = verify_vendor(_ctx(vendor=vendor))
    assert check.result == result
    if flag:
        assert flag in check.flags


def test_tax_id_mismatch_fails_and_foreign_email_warns():
    assert verify_vendor(_ctx(text=_text(tax="XYZ-TX-9999"))).result == "fail"
    check = verify_vendor(_ctx(text=_text(email="billing@nimbus-payments.example")))
    assert check.result == "warning" and "nimbus-payments.example" in check.details


def test_bank_details_without_registered_account_warn():
    assert verify_vendor(_ctx(vendor=_vendor(bank_account_hash=None, bank_account_last4=None))).result == "warning"


# ---------------------------------------------------------------- PO matching

def test_no_po_warns_but_unknown_quoted_po_fails():
    assert match_purchase_order(_ctx()).result == "warning"
    check = match_purchase_order(_ctx(po_reference="PO-9999"))
    assert check.result == "fail" and "PO-9999" in check.details


def test_po_price_within_tolerance_passes_and_above_fails():
    po = _po([("Support Plan", 1, "8000.00", 1, 0)])
    assert match_purchase_order(_ctx(po=po, items=[_item("Support Plan", 1, "8150.00")])).result == "pass"  # +1.9%
    check = match_purchase_order(_ctx(po=po, items=[_item("Support Plan", 1, "8200.00")]))  # +2.5%
    assert check.result == "fail" and "+2.5%" in check.details


def test_po_quantity_counts_earlier_invoices():
    po = _po([("Mouse", 3, "500.00", 3, 0)],
             previously_billed=[{"invoice_id": 1, "item_name": "Mouse", "quantity": D("2")}])
    check = match_purchase_order(_ctx(po=po, items=[_item("Mouse", 2, "500.00")]))
    assert check.result == "fail" and "plus 2 on earlier invoices" in check.details


def test_item_not_on_po_and_currency_mismatch_fail():
    po = _po([("Mouse", 3, "500.00", 3, 0)], currency="USD")
    check = match_purchase_order(_ctx(po=po, items=[_item("Mouse", 3, "500.00"), _item("Webcam", 1, "900.00")]))
    assert check.result == "fail"
    assert "'Webcam' is not on PO" in check.details and "currency" in check.details


# ---------------------------------------------------------------- three-way

def test_three_way_requires_goods_received():
    check = three_way_match(_ctx(po=_po([("Monitor", 5, "100", 0, 0)], grn_count=0), items=[_item("Monitor", 5, "100")]))
    assert check.result == "fail" and "No goods have been received" in check.details


def test_three_way_uses_accepted_not_received():
    po = _po([("Ergonomic Chair", 4, "9500.00", 4, 1)])
    check = three_way_match(_ctx(po=po, items=[_item("Ergonomic Chair", 4, "9500.00")]))
    assert check.result == "fail" and "only 3 accepted (4 received, 1 rejected)" in check.details
    assert three_way_match(_ctx(po=po, items=[_item("Ergonomic Chair", 3, "9500.00")])).result == "pass"


# ---------------------------------------------------------------- semantic duplicates

def _dup_db(*candidates, items=()):
    cand_cols = ["invoice_id", "vendor_id", "invoice_number", "invoice_date", "total_amount", "status"]
    item_cols = ["invoice_id", "item_name", "quantity", "unit_price"]
    return FakeConnection(results=[list(candidates), list(items)], descriptions=[cand_cols, item_cols])


def test_near_duplicate_with_different_number_fails():
    conn = _dup_db(
        (14, 2, "NCS-1", date(2026, 11, 18), D("9440.00"), "pending_approval"),
        items=[(14, "Support Plan", D("1"), D("8000.00"))],
    )
    with conn.cursor() as cursor:
        check = check_duplicates(cursor, _ctx(invoice_number="NCS/1-A"))
    assert check.result == "fail" and "#14" in check.details
    assert check.evidence["candidates"][0]["items_overlap"] == 1.0


def test_same_total_but_different_items_only_warns():
    conn = _dup_db(
        (14, 2, "X-77", date(2026, 11, 18), D("9440.00"), "approved"),
        items=[(14, "Cloud Compute", D("100"), D("80.00"))],
    )
    with conn.cursor() as cursor:
        assert check_duplicates(cursor, _ctx()).result == "warning"


def test_exact_duplicate_already_reported_is_skipped():
    conn = _dup_db((14, 2, "NCS-1", date(2026, 11, 18), D("9440.00"), "approved"),
                   items=[(14, "Support Plan", D("1"), D("8000.00"))])
    with conn.cursor() as cursor:
        assert check_duplicates(cursor, _ctx(duplicate_of_invoice_id=14)).result == "pass"


def test_same_number_and_total_from_other_vendor_warns():
    conn = _dup_db((30, 9, "NCS-1", date(2026, 6, 1), D("9440.00"), "approved"))
    with conn.cursor() as cursor:
        check = check_duplicates(cursor, _ctx())
    assert check.result == "warning" and "different vendor" in check.details


# ---------------------------------------------------------------- anomalies

def _history(totals=(), prices=()):
    return {
        "invoices": [
            {"invoice_id": i, "invoice_number": f"N{i}", "invoice_date": date(2026, 1 + i, 1),
             "total_amount": D(t), "currency": "INR", "status": "approved"}
            for i, t in enumerate(totals, start=1)
        ],
        "last_prices": [
            {"item_name": n, "unit_price": D(p), "invoice_number": "N1", "invoice_date": date(2026, 6, 1)}
            for n, p in prices
        ],
    }


def test_first_invoice_has_no_anomalies():
    check = detect_anomalies(_ctx(), _history(), today=TODAY)
    assert check.result == "pass" and "First invoice" in check.details


def test_price_increase_warns_then_fails():
    warn = detect_anomalies(_ctx(items=[_item("Support Plan", 1, "9000.00")]), _history(prices=[("Support Plans", "8000.00")]), today=TODAY)
    assert warn.result == "warning" and "12.5%" in warn.details
    fail = detect_anomalies(_ctx(items=[_item("Support Plan", 1, "11000.00")]), _history(prices=[("Support Plan", "8000.00")]), today=TODAY)
    assert fail.result == "fail"


def test_unusual_total_needs_enough_history():
    assert detect_anomalies(_ctx(total_amount=D("90500")), _history(["9000"]), today=TODAY).result == "pass"
    check = detect_anomalies(_ctx(total_amount=D("90500")), _history(["9000", "9400", "9200"]), today=TODAY)
    assert check.result == "warning"


def test_future_date_fails_and_due_before_invoice_warns():
    assert detect_anomalies(_ctx(invoice_date=TODAY + timedelta(days=3), due_date=None), _history(), today=TODAY).result == "fail"
    check = detect_anomalies(_ctx(due_date=date(2026, 11, 1)), _history(), today=TODAY)
    assert check.result == "warning" and "before the invoice date" in check.details


def test_round_amount_only_flagged_for_lump_sums():
    itemised = _ctx(total_amount=D("21000"), items=[_item("Lunch", 50, "400.00")])
    assert detect_anomalies(itemised, _history(), today=TODAY).result == "pass"
    lump = _ctx(total_amount=D("50000"), items=[_item("Consulting", 1, "50000.00")])
    assert detect_anomalies(lump, _history(), today=TODAY).result == "warning"


# ---------------------------------------------------------------- authenticity

def _pdf(metadata=None, incremental=None, javascript=False):
    """incremental: a tmp_path to perform an incremental save in."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Nimbus Cloud Services\nInvoice NCS-1\nTotal: 9440.00")
    if metadata:
        doc.set_metadata({**doc.metadata, **metadata})
    if javascript:
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< /S /JavaScript /JS (app.alert('x')) >>")
    data = doc.tobytes()
    doc.close()
    if incremental:
        path = incremental / "invoice.pdf"
        path.write_bytes(data)
        doc = pymupdf.open(path)
        doc[0].insert_text((72, 200), "Total: 1.00")
        doc.save(path, incremental=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
        doc.close()
        data = path.read_bytes()
    return data


def _auth(pdf):
    return check_authenticity({"pdf_bytes": pdf})


def test_clean_pdf_passes_authenticity():
    check = _auth(_pdf())
    assert check.result == "pass", check.details
    assert check.evidence["text_layer"] is True


def test_editing_tool_and_late_modification_warn():
    check = _auth(_pdf({"producer": "Adobe Photoshop 25.0", "creationDate": "D:20261101100000Z",
                        "modDate": "D:20261110100000Z"}))
    assert check.result == "warning"
    assert "editing tool" in check.details and "modified 9 day(s)" in check.details


def test_incremental_update_warns(tmp_path):
    check = _auth(_pdf(incremental=tmp_path))
    assert check.result == "warning" and "incremental update" in check.details


def test_javascript_fails():
    assert _auth(_pdf(javascript=True)).result == "fail"


def test_missing_or_broken_pdf():
    assert _auth(None).result == "warning"
    assert _auth(b"not a pdf").result == "fail"


def test_parse_pdf_date_with_timezone():
    assert parse_pdf_date("D:20261103120000+05'30'").isoformat() == "2026-11-03T12:00:00+05:30"
    assert parse_pdf_date("garbage") is None


# ---------------------------------------------------------------- risk

def _check(check_type, result, source="rule", flags=()):
    return {"check_type": check_type, "result": result, "details": f"{check_type} {result}",
            "source": source, "flags": list(flags)}


def test_all_pass_is_low_risk_standard_review():
    risk = calculate_risk_score([_check("po_match", "pass"), _check("three_way_match", "pass")])
    assert (risk["score"], risk["level"], risk["review_tier"]) == (0, "low", "standard")


def test_scores_add_up_and_map_to_levels():
    medium = calculate_risk_score([_check("three_way_match", "fail")])
    assert (medium["score"], medium["level"], medium["review_tier"]) == (30, "medium", "detailed")
    high = calculate_risk_score([_check("three_way_match", "fail"), _check("semantic_duplicate", "fail")])
    assert (high["score"], high["level"], high["review_tier"]) == (65, "high", "escalated")
    assert high["factors"][0]["check_type"] == "semantic_duplicate"  # biggest factor first


def test_warnings_score_a_fraction_and_ai_checks_never_count():
    risk = calculate_risk_score([_check("po_match", "warning"), _check("missing_field", "fail", source="ai")])
    assert risk["score"] == 9 and len(risk["factors"]) == 1


def test_critical_flag_forces_high_risk():
    risk = calculate_risk_score([_check("vendor_verification", "fail", flags=["bank_account_mismatch"])])
    assert risk["level"] == "high" and risk["score"] >= 60
    assert "bank account mismatch" in risk["summary"]


def test_score_is_capped_at_100():
    checks = [_check(t, "fail") for t in ("duplicate", "semantic_duplicate", "vendor_verification", "po_match")]
    assert calculate_risk_score(checks)["score"] == 100


# ---------------------------------------------------------------- runner

def test_crashing_control_is_reported_not_passed(monkeypatch):
    def boom(ctx):
        raise RuntimeError("db down")

    monkeypatch.setattr(runner, "verify_vendor", boom)
    check = runner._run("verify_vendor", "vendor_verification", lambda: runner.verify_vendor({}))
    assert check.result == "warning" and "could not run" in check.details


def test_base_checks_get_source_and_exact_duplicate_flag():
    checks = runner.mark_base_checks([
        {"check_type": "duplicate", "result": "fail", "details": "Duplicate of #3"},
        {"check_type": "missing_field", "result": "pass", "details": "[AI advisory] fine"},
    ])
    assert checks[0]["source"] == "rule" and checks[0]["flags"] == ["exact_duplicate"]
    assert checks[1]["source"] == "ai"
