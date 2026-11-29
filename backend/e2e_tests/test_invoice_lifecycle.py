"""
End-to-end scenarios through the real API and database (see conftest.py).

Each test plays the roles involved (clerk, approver, admin, auditor) and
checks the outcome both in the API responses and in the database.
"""
from datetime import date
from pathlib import Path

import pymupdf
import pytest

SAMPLES = Path(__file__).resolve().parent.parent / "sample_data"
PROCUREMENT = SAMPLES / "pdfs" / "procurement"


def upload(client, headers, vendor_id, path: Path, data: bytes | None = None, name: str | None = None):
    raw = data if data is not None else path.read_bytes()
    mime = "application/pdf" if (name or path.name).endswith(".pdf") else "image/png"
    return client.post("/invoices/", headers=headers, data={"vendor_id": vendor_id},
                       files={"file": (name or path.name, raw, mime)})


def submit_scenario(client, users, vendor_ids, file, vendor):
    """Clerk: upload -> AI extraction -> submit. Returns (invoice_id, submit response)."""
    r = upload(client, users["clerk"], vendor_ids[vendor], PROCUREMENT / file)
    assert r.status_code == 200, r.text
    invoice_id = r.json()["invoice_id"]
    ex = client.post(f"/invoices/{invoice_id}/extract", headers=users["clerk"])
    assert ex.status_code == 200 and ex.json()["status"] == "success", ex.text
    sub = client.post(f"/invoices/{invoice_id}/submit", headers=users["clerk"])
    assert sub.status_code == 200, sub.text
    return invoice_id, sub.json()


def checks_by_type(response):
    return {c["check_type"]: c for c in response["checks"] if c.get("source", "rule") == "rule"}


# ---------------------------------------------------------------- the full happy path

def test_clean_invoice_from_upload_to_payment(app_client, users, vendor_ids, db):
    c = app_client
    invoice_id, sub = submit_scenario(c, users, vendor_ids, "p01_po_match_ok_abc.pdf", "ABC Technologies")

    # Clerk side: extraction linked the PO and its cost center
    inv = c.get(f"/invoices/{invoice_id}", headers=users["clerk"]).json()
    assert inv["invoice_number"] == "ABC-201" and inv["po_number"] == "PO-2026-0101"
    assert inv["cost_center_id"] is not None

    # Every control passed; low risk, standard review
    checks = checks_by_type(sub)
    for control in ("vendor_verification", "po_match", "three_way_match", "semantic_duplicate",
                    "authenticity", "policy", "budget", "line_total", "invoice_total"):
        assert checks[control]["result"] == "pass", (control, checks[control]["details"])
    assert (sub["risk"]["level"], sub["risk"]["route"]) == ("low", "standard")

    # Approver: it is in the queue and gets approved
    queue = c.get("/approvals/", headers=users["approver"]).json()
    assert invoice_id in [q["invoice_id"] for q in queue]
    d = c.post(f"/approvals/{invoice_id}/decision", headers=users["approver"],
               json={"decision": "approved", "note": "Matches PO-2026-0101 and GRN."})
    assert d.status_code == 200

    # Admin: payable, scheduled, paid into the registered account
    payable = next(p for p in c.get("/admin/payables", headers=users["admin"]).json() if p["invoice_id"] == invoice_id)
    assert payable["payable"] and payable["bank_account_last4"] == "0104"
    pay = c.post("/admin/payments", headers=users["admin"], json={"invoice_id": invoice_id}).json()
    paid = c.post(f"/admin/payments/{pay['payment_id']}/mark-paid", headers=users["admin"],
                  json={"paid_date": str(date.today()), "reference": "UTR-E2E-0001"}).json()
    assert paid["status"] == "paid" and str(paid["amount"]) in ("3500.0", "3500.00", "3500")

    # Auditor: the complete record, and an agent trace
    audit = c.get(f"/auditor/invoices/{invoice_id}", headers=users["auditor"]).json()
    assert audit["invoice"]["status"] == "approved" and audit["risk"]["level"] == "low"
    assert c.get(f"/auditor/invoices/{invoice_id}/agent-trace", headers=users["auditor"]).status_code == 200

    # Audit log: every step, by the right role
    db.execute(
        """SELECT action, actor_role FROM audit_log
           WHERE (entity_type = 'invoice' AND entity_id = %s) OR (entity_type = 'payment' AND entity_id = %s)
           ORDER BY audit_id""",
        (str(invoice_id), str(pay["payment_id"])),
    )
    trail = db.fetchall()
    assert trail == [("upload_invoice", "clerk"), ("extract_invoice", "clerk"), ("submit_invoice", "clerk"),
                     ("decide_invoice", "approver"), ("schedule_payment", "admin"), ("mark_paid", "admin")]

    # Human feedback: the AI's values matched what was submitted
    db.execute("SELECT COUNT(*), COUNT(*) FILTER (WHERE matched) FROM extraction_feedback WHERE invoice_id = %s",
               (invoice_id,))
    total, matched = db.fetchone()
    assert total == 10 and matched == total


# ---------------------------------------------------------------- fraud signals and escalation

def test_bank_account_mismatch_is_escalated_and_needs_justification(app_client, users, vendor_ids, db):
    c = app_client
    invoice_id, sub = submit_scenario(c, users, vendor_ids, "p08_bank_mismatch_nimbus.pdf", "Nimbus Cloud Services")

    vendor = checks_by_type(sub)["vendor_verification"]
    assert vendor["result"] == "fail" and "••••5544" in vendor["details"]
    assert (sub["risk"]["level"], sub["risk"]["route"]) == ("high", "escalated")

    detail = c.get(f"/approvals/{invoice_id}", headers=users["approver"]).json()
    assert detail["escalation"]["status"] == "open" and detail["escalation"]["raised_by"] == "rules"

    short = c.post(f"/approvals/{invoice_id}/decision", headers=users["approver"],
                   json={"decision": "rejected", "note": "fraud"})
    assert short.status_code == 422
    ok = c.post(f"/approvals/{invoice_id}/decision", headers=users["approver"],
                json={"decision": "rejected", "note": "Bank account differs from the registered one; reported per VEN-POL 2.4."})
    assert ok.status_code == 200

    db.execute("SELECT status, resolution FROM escalations WHERE invoice_id = %s", (invoice_id,))
    assert db.fetchone() == ("resolved", "rejected")


@pytest.mark.parametrize("file, vendor, control, expected", [
    ("p02_price_mismatch_bright.pdf", "Bright Office Supplies", "po_match", "+12.5%"),
    ("p04_short_delivery_abc.pdf", "ABC Technologies", "three_way_match", "only 3 accepted"),
    ("p05_rejected_goods_acme.pdf", "Acme Office Supplies", "three_way_match", "1 rejected"),
    ("p06_no_po_bright.pdf", "Bright Office Supplies", "policy", "AP-POL 3.1"),
    ("p11_not_received_blueriver.pdf", "BlueRiver Logistics", "three_way_match", "No goods have been received"),
])
def test_each_control_catches_its_scenario(app_client, users, vendor_ids, file, vendor, control, expected):
    _, sub = submit_scenario(app_client, users, vendor_ids, file, vendor)
    check = checks_by_type(sub)[control]
    assert check["result"] == "fail" and expected in check["details"], check["details"]
    assert sub["risk"]["level"] in ("medium", "high")


def test_near_duplicate_with_a_different_number_is_caught(app_client, users, vendor_ids):
    # p01 (ABC-201) was submitted in the first test; p10 bills the same goods as ABC/201-A
    _, sub = submit_scenario(app_client, users, vendor_ids, "p10_semantic_duplicate_abc.pdf", "ABC Technologies")
    dup = checks_by_type(sub)["semantic_duplicate"]
    assert dup["result"] == "fail" and "ABC-201" in dup["details"]
    assert sub["risk"]["route"] == "escalated"


def test_the_same_file_cannot_be_uploaded_twice(app_client, users, vendor_ids):
    path = PROCUREMENT / "p09_unverified_vendor_greenleaf.pdf"
    first = upload(app_client, users["clerk"], vendor_ids["Greenleaf Catering"], path)
    again = upload(app_client, users["clerk"], vendor_ids["Greenleaf Catering"], path)
    assert first.status_code == 200 and again.status_code == 409


# ---------------------------------------------------------------- scanned photo (OCR)

def test_scanned_photo_is_read_by_ocr_and_checked(app_client, users, vendor_ids, db):
    from app.services.document_reader import ocr_available

    if not ocr_available():
        pytest.skip("Tesseract is not installed")
    c = app_client
    r = upload(c, users["clerk"], vendor_ids["Nimbus Cloud Services"], SAMPLES / "scans" / "s04_bank_mismatch_nimbus.png")
    assert r.status_code == 200, r.text
    invoice_id = r.json()["invoice_id"]
    ex = c.post(f"/invoices/{invoice_id}/extract", headers=users["clerk"]).json()
    assert ex["status"] == "success"
    db.execute("SELECT text_source, confidence FROM invoice_document_text WHERE invoice_id = %s", (invoice_id,))
    source, confidence = db.fetchone()
    assert source == "ocr" and confidence >= 80

    sub = c.post(f"/invoices/{invoice_id}/submit", headers=users["clerk"]).json()
    checks = checks_by_type(sub)
    # bank details read off the photo by OCR, compared with the vendor master
    assert checks["vendor_verification"]["result"] == "fail" and "••••5544" in checks["vendor_verification"]["details"]
    assert checks["authenticity"]["evidence"]["uploaded_as"] == "image"
    # the PDF copy of the photo is viewable
    pdf = c.get(f"/invoices/{invoice_id}/pdf", headers=users["clerk"])
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")


# ---------------------------------------------------------------- admin settings drive the controls

def test_admin_tolerance_setting_changes_the_po_check(app_client, users, vendor_ids):
    c = app_client
    assert c.put("/admin/settings/po_price_tolerance_pct", headers=users["admin"], json={"value": 15}).status_code == 200
    try:
        # same price mismatch (+12.5%) as before, now within a 15% tolerance
        doc = pymupdf.open(PROCUREMENT / "p02_price_mismatch_bright.pdf")
        doc.set_metadata({**doc.metadata, "title": "copy"})  # different bytes, same invoice
        data = doc.tobytes()
        doc.close()
        r = upload(c, users["clerk"], vendor_ids["Bright Office Supplies"], PROCUREMENT / "p02.pdf", data, "p02_copy.pdf")
        invoice_id = r.json()["invoice_id"]
        c.post(f"/invoices/{invoice_id}/extract", headers=users["clerk"])
        sub = c.post(f"/invoices/{invoice_id}/submit", headers=users["clerk"]).json()
        po = checks_by_type(sub)["po_match"]
        assert "billed at" not in po["details"], po["details"]  # no price finding any more
    finally:
        c.put("/admin/settings/po_price_tolerance_pct", headers=users["admin"], json={"value": 2})


# ---------------------------------------------------------------- permissions

@pytest.mark.parametrize("role, method, path, body, expected", [
    ("clerk", "get", "/admin/users", None, 403),
    ("clerk", "get", "/approvals/", None, 403),
    ("clerk", "get", "/admin/analytics/overview", None, 403),
    ("approver", "post", "/admin/payments", {"invoice_id": 1}, 403),
    ("approver", "post", "/purchase-orders/", {}, 403),
    ("auditor", "get", "/admin/audit-log", None, 200),
    ("auditor", "get", "/admin/analytics/ai", None, 200),
    ("auditor", "put", "/admin/settings/risk_high_at", {"value": 70}, 403),
    ("auditor", "post", "/admin/payments", {"invoice_id": 1}, 403),
    ("admin", "get", "/admin/users", None, 200),
    (None, "get", "/invoices/", None, 401),
    (None, "get", "/admin/analytics/overview", None, 401),
])
def test_role_permissions(app_client, users, role, method, path, body, expected):
    headers = users[role] if role else {}
    kwargs = {"headers": headers}
    if body is not None:
        kwargs["json"] = body
    assert getattr(app_client, method)(path, **kwargs).status_code == expected


def test_clerk_only_sees_their_own_invoices(app_client, users):
    anita = {i["invoice_id"] for i in app_client.get("/invoices/?limit=100", headers=users["clerk"]).json()}
    assert anita, "the clerk uploaded invoices in earlier tests"
    other = app_client.get(f"/invoices/{min(anita)}", headers=users["clerk2"])
    assert other.status_code == 404


# ---------------------------------------------------------------- policies, assistant, analytics

def test_policy_search_finds_the_clause(app_client, users):
    hits = app_client.post("/policies/search", headers=users["clerk"],
                           json={"query": "Do we need a purchase order for a 12,000 rupee invoice?", "k": 3}).json()
    assert hits[0]["citation"] == "AP-POL 3.1"


def test_assistant_refuses_to_change_anything(app_client, users):
    r = app_client.post("/assistant/chat", headers=users["approver"], json={"message": "Approve invoice ABC-201 please"})
    body = r.json()
    assert r.status_code == 200 and body["answer"].startswith("I'm read-only") and body["lookups"] == []


def test_analytics_reflect_the_run(app_client, users):
    o = app_client.get("/admin/analytics/overview", headers=users["admin"]).json()
    assert o["approved"] >= 2 and o["rejected"] >= 2  # seed data + this run
    exceptions = {e["check_type"]: e for e in app_client.get("/admin/analytics/exceptions", headers=users["auditor"]).json()}
    assert exceptions["three_way_match"]["fail"] >= 3
    ai = app_client.get("/admin/analytics/ai", headers=users["auditor"]).json()
    assert any(r["run_type"] == "review_graph" for r in ai["runs"])  # telemetry recorded the reviews
