"""
End-to-end tests: the real API, a real PostgreSQL database, real migrations,
seeds, controls, risk scoring, OCR, policy search, payments and audit log.

Only the LLM is replaced, by a deterministic stand-in that returns each
sample invoice's known values, so results are repeatable and need no AI
provider. (Model quality is measured separately, against the live model.)

SAFETY: the tests run in their own database, invoice_processing_e2e, which
is dropped and rebuilt at the start of every run. Your development database
is never touched. Uploaded files the tests create are removed afterwards.

Run (from the backend folder):
    pytest e2e_tests
Requires PostgreSQL with the credentials in backend/.env. The scanned-photo
test also needs Tesseract (skipped otherwise).
"""
import json
import os
import re
import sys
from pathlib import Path

from dotenv import dotenv_values

BACKEND = Path(__file__).resolve().parent.parent
E2E_DB = "invoice_processing_e2e"

# --- configure BEFORE any app module is imported --------------------------
for key, value in dotenv_values(BACKEND / ".env").items():
    if value is not None:
        os.environ.setdefault(key, value)
os.environ.update({
    "DB_NAME": E2E_DB,
    "AI_PROVIDER": "local",
    "AI_TELEMETRY_ENABLED": "true",        # exercise the observability path too
    "AI_POLICY_REVIEW_ENABLED": "false",   # advisory LLM steps off: deterministic runs
    "AGENT_ORCHESTRATOR_ENABLED": "false",
    "VISION_ENABLED": "false",
})
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pytest  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

import database  # noqa: E402

assert database.DB_NAME == E2E_DB, "refusing to run end-to-end tests outside the e2e database"


def _rebuild_database() -> None:
    admin = create_engine(database.build_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{E2E_DB}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{E2E_DB}"'))
    finally:
        admin.dispose()
    database.engine.dispose()

    import init_db

    argv = sys.argv
    sys.argv = ["init_db.py"]
    try:
        init_db.main()  # tables, raw-SQL migrations, all seed data
    finally:
        sys.argv = argv


# --- deterministic stand-in for the LLM ------------------------------------
def _known_invoices() -> dict:
    from sample_data.create_procurement_samples import build
    from sample_data.procurement_data import SCENARIOS

    known = {}
    for sc in SCENARIOS:
        inv = build(sc)
        known[sc["number"]] = {
            "invoice_number": sc["number"],
            "invoice_date": sc["date"].isoformat(),
            "due_date": inv["due"].isoformat(),
            "currency": sc["currency"],
            "subtotal": float(inv["subtotal"]),
            "tax_amount": float(inv["tax"]),
            "total_amount": float(inv["total"]),
            "po_number": sc["po"],
            "items": [{"line_no": n, "item_name": i["name"], "quantity": i["qty"],
                       "unit_price": float(i["unit_price"]), "line_total": float(i["line_total"])}
                      for n, i in enumerate(inv["items"], 1)],
        }
    return known


def fake_chat_completion(known: dict):
    def chat(messages, max_tokens=2000, step_name="chat_completion", model=None):
        system = messages[0]["content"] if isinstance(messages[0]["content"], str) else ""
        if "invoice review assistant" in system:      # advisory review at submit
            return json.dumps({"checks": []})
        text_ = "\n".join(m["content"] for m in messages if isinstance(m["content"], str))
        normalized = re.sub(r"[^A-Z0-9]", "", text_.upper())
        # Longest number first: "ABC-201" must not match inside "ABC/201-A"
        for number in sorted(known, key=len, reverse=True):
            if re.sub(r"[^A-Z0-9]", "", number.upper()) in normalized:
                return json.dumps(known[number])
        return json.dumps({"invoice_number": None, "currency": "INR", "items": []})
    return chat


@pytest.fixture(scope="session")
def app_client():
    _rebuild_database()

    from fastapi.testclient import TestClient

    from agent import agent as agent_module
    from app.core.config import UPLOAD_DIR
    from app.main import app

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    before = set(UPLOAD_DIR.iterdir())
    original = agent_module.chat_completion
    agent_module.chat_completion = fake_chat_completion(_known_invoices())
    try:
        with TestClient(app) as client:
            yield client
    finally:
        agent_module.chat_completion = original
        for path in set(UPLOAD_DIR.iterdir()) - before:  # only files this run created
            path.unlink(missing_ok=True)


@pytest.fixture(scope="session")
def login(app_client):
    tokens = {}

    def _login(email: str) -> dict:
        if email not in tokens:
            r = app_client.post("/auth/login", data={"username": email, "password": os.getenv("SEED_USER_PASSWORD", "Password@123")})
            assert r.status_code == 200, r.text
            tokens[email] = {"Authorization": f"Bearer {r.json()['access_token']}"}
        return tokens[email]
    return _login


@pytest.fixture(scope="session")
def users(login):
    return {
        "clerk": login("anita.clerk@example.com"),
        "clerk2": login("vikram.clerk@example.com"),
        "approver": login("rahul.approver@example.com"),
        "auditor": login("meera.auditor@example.com"),
        "admin": login("admin@example.com"),
    }


@pytest.fixture(scope="session")
def vendor_ids(app_client, users):
    return {v["vendor_name"]: v["vendor_id"] for v in app_client.get("/vendors/", headers=users["clerk"]).json()}


@pytest.fixture(scope="session")
def db():
    """Raw SQL access to the e2e database for assertions."""
    from app.db.database import get_connection_db

    conn = get_connection_db()
    conn.autocommit = True
    yield conn.cursor()
    conn.close()
