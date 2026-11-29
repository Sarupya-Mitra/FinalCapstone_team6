"""
Seed the demo procurement policies (indexed for RAG) and the deterministic
policy rules that enforce their machine-checkable clauses.

Runs from init_db.py, or on its own:
    python sample_data/seed_policies.py

Idempotent: documents are upserted by code (only re-indexed when their
text changed); rules are inserted once and never overwrite edits.
The first run downloads the local embedding model (~130 MB).
"""
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from agent.rag.store import ingest_document, sha256_text  # noqa: E402
from app.db.database import get_connection_db  # noqa: E402

POLICY_DIR = Path(__file__).parent / "policies"

DOCUMENTS = [
    {"code": "AP-POL", "file": "AP-POL_accounts_payable_policy.md", "title": "Accounts Payable Invoice Policy",
     "version": "2.1", "category": "accounts_payable", "effective_date": "2026-04-01"},
    {"code": "VEN-POL", "file": "VEN-POL_vendor_management_policy.md", "title": "Vendor Management Policy",
     "version": "1.4", "category": "vendor_management", "effective_date": "2026-01-01"},
    {"code": "PRC-POL", "file": "PRC-POL_procurement_policy.md", "title": "Procurement Policy",
     "version": "3.0", "category": "procurement", "effective_date": "2026-04-01"},
]

# (rule_key, description, params, severity, document code, clause)
RULES = [
    ("po_required_above", "A purchase order is required above the threshold amount.",
     {"amounts": {"INR": 10000, "USD": 150, "EUR": 140}}, "fail", "AP-POL", "3.1"),
    ("unverified_vendor_limit", "Invoices above the limit need a verified vendor.",
     {"amounts": {"INR": 25000, "USD": 300, "EUR": 280}}, "fail", "VEN-POL", "2.2"),
    ("max_invoice_age_days", "Invoices must be submitted within the maximum age.",
     {"days": 90}, "warning", "AP-POL", "2.1"),
    ("allowed_currencies", "Only approved payment currencies are accepted.",
     {"currencies": ["INR", "USD", "EUR"]}, "fail", "AP-POL", "2.4"),
    ("payment_terms_match", "Invoices may not demand payment earlier than the agreed terms.",
     {"tolerance_days": 0}, "warning", "AP-POL", "5.1"),
    ("tax_required_above", "Invoices above the amount must state the tax charged.",
     {"amounts": {"INR": 5000}}, "warning", "AP-POL", "2.3"),
]


def seed_policies(conn=None, verbose: bool = True) -> None:
    own_conn = conn is None
    conn = conn or get_connection_db()
    try:
        with conn.cursor() as cursor:
            ids = {}
            for doc in DOCUMENTS:
                text = (POLICY_DIR / doc["file"]).read_text(encoding="utf-8")
                cursor.execute(
                    "SELECT document_id, content_sha256 FROM policy_documents WHERE code = %s",
                    (doc["code"],),
                )
                row = cursor.fetchone()
                if row and row[1] == sha256_text(text.strip()):
                    ids[doc["code"]] = row[0]
                    if verbose:
                        print(f"  policy {doc['code']:<8} unchanged")
                    continue
                result = ingest_document(
                    cursor, code=doc["code"], title=doc["title"], text=text, version=doc["version"],
                    category=doc["category"], effective_date=doc["effective_date"],
                    source_filename=doc["file"], user={"role": "seed"},
                )
                ids[doc["code"]] = result["document_id"]
                if verbose:
                    print(f"  policy {doc['code']:<8} indexed {result['chunks']} clauses")

            for key, description, params, severity, code, clause in RULES:
                cursor.execute(
                    """
                    INSERT INTO policy_rules (rule_key, description, params, severity, document_id, clause_ref)
                    VALUES (%s, %s, %s::jsonb, %s, %s, %s)
                    ON CONFLICT (rule_key) DO NOTHING
                    """,
                    (key, description, json.dumps(params), severity, ids.get(code), clause),
                )
        conn.commit()
        if verbose:
            print(f"  policy rules          {len(RULES)} ready")
    except Exception:
        conn.rollback()
        raise
    finally:
        if own_conn:
            conn.close()


if __name__ == "__main__":
    seed_policies()
