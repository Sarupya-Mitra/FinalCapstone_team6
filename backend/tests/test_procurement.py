"""Tests for purchase orders, GRNs, invoice<->PO links and procurement helpers."""
from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.routers import grns, invoices, purchase_orders
from app.schemas.purchase_order import GRNCreate, InvoicePOLink, POCreate
from app.services import procurement

CLERK = {"id": 3, "role": "clerk"}
NOW = datetime(2026, 11, 20, 9, 0)

PO_SUMMARY_COLS = [
    "po_id", "po_number", "vendor_id", "vendor_name", "order_date", "expected_delivery_date",
    "currency", "subtotal", "tax_amount", "total_amount", "status", "notes",
    "created_at", "updated_at", "item_count", "grn_count", "invoice_count",
]
PO_ITEM_COLS = ["po_item_id", "line_no", "item_name", "quantity_ordered", "unit_price", "line_total",
                "quantity_received", "quantity_rejected", "quantity_accepted"]


def _po_row(status="open", grn_count=0):
    return (10, "PO-1", 1, "ABC", date(2026, 11, 1), None, "INR", Decimal("3500.00"),
            Decimal("0"), Decimal("3500.00"), status, None, NOW, NOW, 2, grn_count, 0)


def _po_create(**overrides):
    data = {
        "po_number": " PO-1 ", "vendor_id": 1, "order_date": date(2026, 11, 1),
        "tax_amount": "630.00",
        "items": [{"item_name": "Keyboard", "quantity": "2", "unit_price": "1000"},
                  {"item_name": "Mouse", "quantity": "3", "unit_price": "500.005"[:6]}],
    }
    data.update(overrides)
    return POCreate(**data)


def _load_po_results():
    """Results/descriptions consumed by purchase_orders._load_po."""
    return (
        [_po_row(), [(1, 1, "Keyboard", 2, 1000, 2000, 0, 0, 0)], [], []],
        [PO_SUMMARY_COLS, PO_ITEM_COLS, ["grn_id", "grn_number", "received_date", "received_by"],
         ["invoice_id", "invoice_number", "total_amount", "status"]],
    )


# ---------------------------------------------------------------- helpers

def test_normalize_po_number_ignores_case_and_punctuation():
    assert procurement.normalize_po_number(" po-2026/0001 ") == "PO20260001"
    assert procurement.normalize_po_number(None) == ""


def test_bank_hash_is_keyed_and_matches_formatting_variants():
    last4, digest = procurement.hash_bank_account("1234-5678-9012")
    assert last4 == "9012" and len(digest) == 64
    assert procurement.bank_account_matches("1234 5678 9012", digest)
    assert not procurement.bank_account_matches("1234 5678 9013", digest)
    assert not procurement.bank_account_matches("123", digest)


def test_compute_po_lines_calculates_totals_server_side():
    lines, subtotal = procurement.compute_po_lines(_po_create().items)
    assert [line["line_total"] for line in lines] == [Decimal("2000.00"), Decimal("1500.00")]
    assert subtotal == Decimal("3500.00")


# ---------------------------------------------------------------- schemas

def test_po_schema_strips_number_and_uppercases_currency():
    po = _po_create(currency="inr")
    assert po.po_number == "PO-1" and po.currency == "INR"


@pytest.mark.parametrize("override", [
    {"items": []},
    {"expected_delivery_date": date(2026, 10, 1)},
    {"po_number": "   "},
    {"currency": "12A"},
])
def test_po_schema_rejects_invalid(override):
    with pytest.raises(ValidationError):
        _po_create(**override)


def test_grn_schema_rules():
    base = {"grn_number": "G-1", "po_id": 1, "received_date": date(2026, 11, 5), "received_by": "Stores"}
    with pytest.raises(ValidationError):  # rejected > received
        GRNCreate(**base, items=[{"po_item_id": 1, "quantity_received": 1, "quantity_rejected": 2}])
    with pytest.raises(ValidationError):  # same line twice
        GRNCreate(**base, items=[{"po_item_id": 1, "quantity_received": 1}] * 2)
    with pytest.raises(ValidationError):  # nothing received
        GRNCreate(**base, items=[{"po_item_id": 1, "quantity_received": 0}])


# ---------------------------------------------------------------- purchase orders

def test_create_po_computes_totals_and_commits(fake_db):
    results, descriptions = _load_po_results()
    conn = fake_db(
        "app.routers.purchase_orders",
        results=[(True, "verified"), (10,), *results],
        descriptions=[[], [], [], [], *descriptions],
    )

    purchase_orders.create_purchase_order(_po_create(), current_user=CLERK)

    insert = next(p for sql, p in conn.executed if sql.startswith("INSERT INTO purchase_orders"))
    # subtotal, tax, total are computed, not taken from the client
    assert insert[5:8] == (Decimal("3500.00"), Decimal("630.00"), Decimal("4130.00"))
    assert insert[-3:] == ("clerk", 3, None)  # creator, then cost center (none given)
    items = [p for sql, p in conn.executed if sql.startswith("INSERT INTO purchase_order_items")]
    assert len(items) == 2
    assert conn.committed


@pytest.mark.parametrize("vendor_row, detail", [
    (None, "Vendor not found"),
    ((False, "verified"), "Vendor is inactive"),
    ((True, "suspended"), "Vendor is suspended"),
])
def test_create_po_rejects_bad_vendor(fake_db, vendor_row, detail):
    conn = fake_db("app.routers.purchase_orders", results=[vendor_row])
    with pytest.raises(HTTPException) as exc:
        purchase_orders.create_purchase_order(_po_create(), current_user=CLERK)
    assert detail in exc.value.detail
    assert conn.rolled_back and not conn.committed


def test_update_po_refused_after_goods_receipt(fake_db):
    conn = fake_db("app.routers.purchase_orders", results=[("partially_received", 1, 1, 0)])
    with pytest.raises(HTTPException) as exc:
        purchase_orders.update_purchase_order(10, _po_create(), current_user=CLERK)
    assert exc.value.status_code == 400
    assert not any(sql.startswith("UPDATE") for sql, _ in conn.executed)


def test_cancel_po_refused_with_active_invoices(fake_db):
    fake_db("app.routers.purchase_orders", results=[("open", 0, 1)])
    with pytest.raises(HTTPException) as exc:
        purchase_orders.cancel_purchase_order(10, current_user=CLERK)
    assert "active invoices" in exc.value.detail


def test_cancel_open_po_without_activity(fake_db):
    results, descriptions = _load_po_results()
    conn = fake_db("app.routers.purchase_orders", results=[("open", 0, 0), *results],
                   descriptions=[[], [], *descriptions])
    purchase_orders.cancel_purchase_order(10, current_user=CLERK)
    assert ("UPDATE purchase_orders SET status = %s, updated_at = now() WHERE po_id = %s",
            ("cancelled", 10)) in conn.executed
    assert conn.committed


def test_list_po_filters_are_parameterised(fake_db):
    conn = fake_db("app.routers.purchase_orders", results=[[]], descriptions=[PO_SUMMARY_COLS])
    purchase_orders.list_purchase_orders(vendor_id=1, status="open", q="0101'; drop", current_user=CLERK)
    sql, params = conn.executed[0]
    assert "drop" not in sql
    assert params == [1, "open", "%0101'; drop%"]


# ---------------------------------------------------------------- GRNs

def _grn(**items):
    return GRNCreate(grn_number="GRN-1", po_id=10, received_date=date(2026, 11, 5),
                     received_by="Stores", items=[{"po_item_id": 1, **items}])


def test_grn_refused_for_closed_po(fake_db):
    fake_db("app.routers.grns", results=[("closed", date(2026, 11, 1))])
    with pytest.raises(HTTPException) as exc:
        grns.create_grn(_grn(quantity_received=1), current_user=CLERK)
    assert "'closed'" in exc.value.detail


def test_grn_refused_before_order_date(fake_db):
    fake_db("app.routers.grns", results=[("open", date(2026, 11, 10))])
    with pytest.raises(HTTPException) as exc:
        grns.create_grn(_grn(quantity_received=1), current_user=CLERK)
    assert "order date" in exc.value.detail


def test_grn_refused_for_line_of_another_po(fake_db):
    fake_db("app.routers.grns", results=[("open", date(2026, 11, 1)), [(2, 1, 5, 0)]])
    with pytest.raises(HTTPException) as exc:
        grns.create_grn(_grn(quantity_received=1), current_user=CLERK)
    assert "does not belong" in exc.value.detail


def test_grn_refused_when_over_receiving(fake_db):
    # ordered 5, already accepted 4 -> accepting 2 more exceeds the PO
    conn = fake_db("app.routers.grns", results=[("open", date(2026, 11, 1)), [(1, 1, 5, 4)]])
    with pytest.raises(HTTPException) as exc:
        grns.create_grn(_grn(quantity_received=2), current_user=CLERK)
    assert "exceed the ordered quantity" in exc.value.detail
    assert not any(sql.startswith("INSERT") for sql, _ in conn.executed)


def test_grn_rejected_quantity_does_not_count_as_accepted(fake_db):
    grn_cols = ["grn_id", "grn_number", "po_id", "po_number", "vendor_id", "vendor_name",
                "received_date", "received_by", "notes", "created_at"]
    conn = fake_db(
        "app.routers.grns",
        results=[("open", date(2026, 11, 1)), [(1, 1, 5, 4)], (7,), ("partially_received",),
                 (7, "GRN-1", 10, "PO-1", 1, "ABC", date(2026, 11, 5), "Stores", None, NOW), []],
        descriptions=[[], [], [], [], [], grn_cols, ["grn_item_id"]],
    )
    # received 2 but rejected 1 -> accepted 1 -> 4 + 1 = 5 <= 5 ordered
    grns.create_grn(_grn(quantity_received=2, quantity_rejected=1), current_user=CLERK)
    assert any(sql.startswith("UPDATE purchase_orders po SET status") for sql, _ in conn.executed)
    assert conn.committed


# ---------------------------------------------------------------- invoice <-> PO

def test_link_po_of_other_vendor_is_refused(fake_db):
    conn = fake_db("app.routers.invoices", results=[(1, "extracted"), ("PO-9", 2, "open")])
    with pytest.raises(HTTPException) as exc:
        invoices.link_purchase_order(5, InvoicePOLink(po_id=9), current_user=CLERK)
    assert "different vendor" in exc.value.detail
    assert conn.rolled_back


def test_link_po_refused_after_submission(fake_db):
    fake_db("app.routers.invoices", results=[(1, "pending_approval")])
    with pytest.raises(HTTPException) as exc:
        invoices.link_purchase_order(5, InvoicePOLink(po_id=9), current_user=CLERK)
    assert exc.value.status_code == 400


def test_link_and_unlink_po(fake_db):
    conn = fake_db("app.routers.invoices", results=[(1, "extracted"), ("PO-9", 1, "received")])
    result = invoices.link_purchase_order(5, InvoicePOLink(po_id=9), current_user=CLERK)
    assert result == {"invoice_id": 5, "po_id": 9, "po_number": "PO-9"}
    assert conn.committed

    conn = fake_db("app.routers.invoices", results=[(1, "uploaded")])
    result = invoices.link_purchase_order(5, InvoicePOLink(po_id=None), current_user=CLERK)
    assert result["po_id"] is None
    assert conn.executed[-1][1] == (None, 5)


def test_apply_po_reference_matches_normalized_number_of_same_vendor():
    from tests.conftest import FakeConnection

    conn = FakeConnection(results=[(12,)])
    with conn.cursor() as cursor:
        assert procurement.apply_po_reference(cursor, 5, " po-2026-0101 ") == 12
    sql, params = conn.executed[0]
    assert "p.vendor_id = i.vendor_id" in sql
    assert "COALESCE( i.po_id," in sql  # a manual link is never overwritten
    assert params == ("po-2026-0101", "PO20260101", "PO20260101", 5)
    assert "cost_center_id = COALESCE(" in sql  # inherits the PO's cost center


def test_extraction_sanitizer_keeps_po_number():
    from agent.agent import _sanitize_extraction

    assert _sanitize_extraction({"po_number": " PO-2026-0101 "})["po_number"] == "PO-2026-0101"
    assert _sanitize_extraction({"po_number": "null"})["po_number"] is None


# ------------------------------------------------------------------
# Auto-link by items (invoices that print no PO number)
# ------------------------------------------------------------------
def _item(name, qty, price):
    from types import SimpleNamespace
    return SimpleNamespace(item_name=name, quantity=Decimal(str(qty)), unit_price=Decimal(str(price)))


def _po_lines(*rows):
    """rows: (po_id, item_name, quantity, unit_price)"""
    return [(po_id, n, Decimal(str(q)), Decimal(str(p))) for po_id, n, q, p in rows]


def _find(rows, items):
    from tests.conftest import FakeConnection
    conn = FakeConnection(results=[_po_lines(*rows)])
    return procurement.find_pos_by_items(conn.cursor(), 7, items), conn


def test_find_pos_prefers_exact_lines_over_a_bigger_po():
    rows = [(1, "Keyboard", 2, "100"), (2, "Keyboard", 2, "100"), (2, "Mouse", 3, "50")]
    hits, conn = _find(rows, [_item("keyboard ", 2, "100")])
    assert hits == [1]
    sql, params = conn.executed[0]
    assert "NOT IN ('cancelled', 'closed')" in sql and params == (7,)


def test_find_pos_uses_price_to_break_a_tie():
    rows = [(1, "Monitor", 5, "12000"), (2, "Monitor", 5, "11000")]
    assert _find(rows, [_item("Monitor", 5, "11000")])[0] == [2]


def test_find_pos_still_links_when_only_the_price_differs():
    # The price difference is for the PO match check to report
    assert _find([(1, "Printer Ink", 5, "1200")], [_item("Printer Ink", 5, "1350")])[0] == [1]


def test_find_pos_falls_back_to_subset_and_reports_ambiguity():
    rows = [(1, "Paper", 4, "10"), (1, "Stapler", 1, "5"), (2, "Paper", 4, "10"), (2, "Ink", 1, "9")]
    assert _find(rows, [_item("Paper", 4, "10")])[0] == [1, 2]
    assert _find(rows, [_item("Paper", 5, "10")])[0] == []


def test_auto_link_only_links_a_unique_match():
    from tests.conftest import FakeConnection
    conn = FakeConnection(results=[_po_lines((1, "Mouse", 3, "50"), (2, "Mouse", 3, "50"))])
    assert procurement.auto_link_po_by_items(conn.cursor(), 11, 7, [_item("Mouse", 3, "50")]) is None
    assert not any(sql.startswith("UPDATE") for sql, _ in conn.executed)

    conn = FakeConnection(results=[_po_lines((1, "Mouse", 3, "50")), (1,)])
    assert procurement.auto_link_po_by_items(conn.cursor(), 11, 7, [_item("Mouse", 3, "50")]) == 1
    sql, params = conn.executed[1]
    assert sql.startswith("UPDATE invoices") and "po_id IS NULL" in sql and params == (1, 1, 11)
