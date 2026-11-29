"""
End-to-end: bulk upload of mixed formats through the real API, database and
background worker (the LLM is the deterministic stand-in from conftest.py;
the vendor agent is off, so vendor matching is the deterministic path).
"""
import io
import time

import docx
import pymupdf

from app.core.config import settings


def _pdf(lines: list[str]) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    for n, line in enumerate(lines):
        page.insert_text((50, 60 + 16 * n), line, fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def _docx(lines: list[str]) -> bytes:
    document = docx.Document()
    for line in lines:
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


KNOWN_VENDOR_TXT = "\n".join([
    "Nimbus Cloud Services",
    "billing@nimbus-cloud.example",
    "TAX INVOICE  No: NCS-BULK-1   Date: 2026-11-20",
    "Tax ID: NCS-TX-2002",
    "Cloud backup service   1 x 1500.00 = 1500.00",
    "Total 1500.00 INR",
]).encode()

UNKNOWN_VENDOR = [
    "Zenith Stationers Pvt Ltd",
    "14 Park Street, Kolkata",
    "accounts@zenith-stationers.example   +91-33-5550-1234",
    "INVOICE No ZEN-77  Date 2026-11-18",
    "GSTIN: 19ZENIT1234Q1Z9",
    "A4 paper reams  10 x 250.00 = 2500.00",
    "Total 2500.00 INR",
]


def _wait_until_processed(client, headers, batch_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        progress = client.get(f"/bulk-uploads/{batch_id}", headers=headers).json()
        if progress["complete"]:
            return progress
        time.sleep(0.5)
    raise AssertionError(f"batch {batch_id} not processed in time: {progress}")


def test_bulk_upload_matches_vendors_and_suggests_new_ones(app_client, users, vendor_ids, db):
    clerk = users["clerk"]
    batch = app_client.post("/bulk-uploads/", headers=clerk, json={"name": "November post"}).json()
    batch_id = batch["batch_id"]
    assert batch["limits"]["max_files_per_request"] == settings.BULK_MAX_FILES_PER_REQUEST

    files = [
        ("files", ("nimbus.txt", KNOWN_VENDOR_TXT, "text/plain")),
        ("files", ("zenith-1.docx", _docx(UNKNOWN_VENDOR), "application/octet-stream")),
        ("files", ("zenith-2.pdf", _pdf(UNKNOWN_VENDOR[:3] + ["INVOICE No ZEN-78", UNKNOWN_VENDOR[4]]),
                   "application/pdf")),
        ("files", ("legacy.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/msword")),
        ("files", ("nimbus-again.txt", KNOWN_VENDOR_TXT, "text/plain")),   # same bytes as nimbus.txt
    ]
    r = app_client.post(f"/bulk-uploads/{batch_id}/files", headers=clerk, files=files)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] == 3 and body["rejected"] == 2
    errors = {f["filename"]: f.get("error") for f in body["files"] if not f["accepted"]}
    assert "DOCX/XLSX or PDF" in errors["legacy.doc"]
    assert "already in this batch" in errors["nimbus-again.txt"]

    progress = _wait_until_processed(app_client, clerk, batch_id)
    assert progress["counts"]["ready"] == 1
    assert progress["counts"]["needs_vendor"] == 2
    assert progress["vendor_suggestions"] == 1       # both Zenith files -> one suggestion

    items = {i["original_filename"]: i for i in
             app_client.get(f"/bulk-uploads/{batch_id}/items", headers=clerk).json()["items"]}
    nimbus = items["nimbus.txt"]
    assert nimbus["matched_vendor_id"] == vendor_ids["Nimbus Cloud Services"]
    assert nimbus["match_method"] == "deterministic"
    assert any("Tax ID" in reason for reason in nimbus["match_evidence"]["reasons"])
    assert nimbus["source_type"] == "text"

    # One prefilled suggestion for the unknown vendor, covering both files
    suggestions = app_client.get(f"/bulk-uploads/{batch_id}/vendor-suggestions", headers=clerk).json()
    assert len(suggestions) == 1 and suggestions[0]["count"] == 2
    draft = suggestions[0]["draft"]
    assert draft["tax_id"] == "19ZENIT1234Q1Z9"
    assert draft["email_domain"] == "zenith-stationers.example"
    assert draft["contact_reference"] == "accounts@zenith-stationers.example"

    # The clerk edits the name and creates the vendor; both files get it
    vendor = {k: v for k, v in draft.items() if k != "missing_fields" and v is not None}
    vendor["vendor_name"] = "Zenith Stationers"
    r = app_client.post(f"/bulk-uploads/{batch_id}/vendors", headers=clerk,
                        json={"vendor": vendor, "item_ids": suggestions[0]["item_ids"]})
    assert r.status_code == 200, r.text
    assert r.json()["assigned"] == 2
    zenith_id = r.json()["vendor"]["vendor_id"]
    assert r.json()["vendor"]["verification_status"] == "unverified"   # an approver must verify it

    # Confirm everything that is ready -> real invoices, no re-reading
    r = app_client.post(f"/bulk-uploads/{batch_id}/confirm", headers=clerk, json={})
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 3 and r.json()["failed"] == 0

    db.execute(
        """
        SELECT i.vendor_id, i.source_type, f.mime_type, octet_length(f.file_data) > 0, t.text_source
        FROM upload_batch_items b
        JOIN invoices i ON i.invoice_id = b.invoice_id
        JOIN invoice_original_files f ON f.invoice_id = i.invoice_id
        LEFT JOIN invoice_document_text t ON t.invoice_id = i.invoice_id
        WHERE b.batch_id = %s ORDER BY b.item_id
        """,
        (batch_id,),
    )
    rows = db.fetchall()
    assert [r[0] for r in rows] == [vendor_ids["Nimbus Cloud Services"], zenith_id, zenith_id]
    assert [r[1] for r in rows] == ["text", "document", "pdf"]
    assert all(r[3] for r in rows)                       # originals are in the DB
    assert all(r[4] == "text_layer" for r in rows)       # converted files needed no OCR

    # Staging bytes are released once the invoice exists
    db.execute("SELECT count(*) FROM upload_batch_items WHERE batch_id = %s AND file_data IS NOT NULL",
               (batch_id,))
    assert db.fetchone()[0] == 0


def test_bulk_upload_flags_a_file_that_is_already_an_invoice(app_client, users, vendor_ids):
    clerk = users["clerk"]
    raw = _pdf(["Acme Office Supplies", "Tax ID: ACME-TX-1001", "Invoice ACME-SINGLE-1"])
    single = app_client.post("/invoices/", headers=clerk, data={"vendor_id": vendor_ids["Acme Office Supplies"]},
                             files={"file": ("acme.pdf", raw, "application/pdf")})
    assert single.status_code == 200, single.text

    batch_id = app_client.post("/bulk-uploads/", headers=clerk, json={}).json()["batch_id"]
    app_client.post(f"/bulk-uploads/{batch_id}/files", headers=clerk,
                    files=[("files", ("acme-copy.pdf", raw, "application/pdf"))])
    _wait_until_processed(app_client, clerk, batch_id)
    item = app_client.get(f"/bulk-uploads/{batch_id}/items", headers=clerk).json()["items"][0]
    assert item["status"] == "duplicate"
    assert item["duplicate_of_invoice_id"] == single.json()["invoice_id"]


def test_other_clerks_cannot_see_a_batch(app_client, users):
    batch_id = app_client.post("/bulk-uploads/", headers=users["clerk"], json={}).json()["batch_id"]
    assert app_client.get(f"/bulk-uploads/{batch_id}", headers=users["clerk2"]).status_code == 404
    assert app_client.get(f"/bulk-uploads/{batch_id}", headers=users["approver"]).status_code == 403
