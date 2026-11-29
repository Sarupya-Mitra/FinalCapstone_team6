# FinalCapstone_team6 — AI-Powered Invoice Processing & Approval

This repo is the team project for EY Capstone Project 06. It has a React frontend, a FastAPI backend and a PostgreSQL database.
This README covers the **database setup**. You create the database, all of its tables and some fictional sample rows with one command.

## Project layout

```
backend/
  database.py      # Connects to PostgreSQL (SQLAlchemy engine, SessionLocal, Base, get_db)
  models.py        # Table definitions (SQLAlchemy ORM)
  init_db.py       # Creates the database and tables, then inserts sample data
  sql/queries.sql  # The SQL queries the spec asks us to demonstrate
  requirements.txt
  .env.example     # Template for your local backend/.env (do not commit .env)
frontend/
```

## Prerequisites

- **PostgreSQL 14 or later** running on `localhost:5432`.
  - On Windows, open `services.msc` and start **postgresql-x64-16**. You can also run `net start postgresql-x64-16` from an *Administrator* terminal.
- **Python 3.10 or later**

## Setup

```bash
# 1. Go to the backend folder
cd backend

# 2. (Recommended) Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS/Linux

# 3. Install the dependencies
pip install -r requirements.txt

# 4. Set up your connection details
copy .env.example .env          # Windows  (cp on macOS/Linux)
#    Edit .env and set DB_PASSWORD to your local postgres password.
#    The team's default local setup uses: DB_NAME=invoice_processing, DB_PASSWORD=Admin@123
#    backend/.env is the ONLY env file for the backend: it also holds the
#    AI settings (there is no backend/agent/.env). Pick the LLM with AI_PROVIDER:
#    local (Ollama/LM Studio, no key), openrouter, or foundry (Azure AI Foundry).

# 5. Create the database and tables, and insert the sample data
python init_db.py
```

`init_db.py` also applies the raw-SQL migrations in `backend/sql/migrations/`. After pulling new code, run `python migrate.py` to apply only the new ones (`python migrate.py --status` lists them). Never edit a migration that has already been shared; add a new numbered file instead.

You do **not** need to create the `invoice_processing` database by hand. `init_db.py` connects to the default `postgres` database and creates it if it is missing.

Expected output:

```
Created database 'invoice_processing'.
Connected: PostgreSQL 16.x
Tables ready: approvers, auditors, clerks, extraction_runs, invoice_approvals, invoice_checks, invoice_corrections, invoice_files, invoice_items, invoices, vendors
  vendors              3 rows
  invoices             7 rows
  ...
Seed data inserted.
```

### Re-running

| Command | Effect |
|---|---|
| `python init_db.py` | Safe to run again. It creates any missing tables and inserts the sample data only when the tables are empty. |
| `python init_db.py --reset` | **Deletes all tables and data**, then recreates the tables and inserts the sample data again. |
| `python init_db.py --no-seed` | Creates the tables without any sample data. |

## Using the connection in FastAPI

```python
from fastapi import Depends
from sqlalchemy.orm import Session
from database import get_db
from models import Vendor

@app.get("/vendors")
def list_vendors(db: Session = Depends(get_db)):
    return db.query(Vendor).all()
```

## Data model

```
vendors 1───* invoices 1───* invoice_items
                  │  1───* invoice_checks
                  │  1───* extraction_runs      (raw AI output, never overwritten)
                  │  1───* invoice_corrections  (clerk edits: old → new value)
                  │  1───* invoice_approvals    (human decisions, append-only)
                  │  1───1 invoice_files        (compressed PDF bytes, <= 1 MB)
                  └── duplicate_of_invoice_id → invoices (self-reference for flagged duplicates)
```

| Table | Purpose |
|---|---|
| `clerks` / `approvers` | Login accounts for the two active roles (argon2-hashed passwords). |
| `auditors` | Login accounts for the read-only auditor role (trace extraction, corrections and decisions). No API endpoints use it yet. |
| `vendors` | Vendor master records: name (unique), contact reference, tax id and an active flag. |
| `invoices` | One row per uploaded PDF. Stores the source file reference (`file_path`, `original_filename`, `file_size_bytes`) separately from the current verified fields (number, dates, subtotal, tax, total). Also stores `status` and `is_verified`. |
| `invoice_items` | Line items. `line_total` is the amount printed on the document. The app recalculates `quantity × unit_price` itself. |
| `invoice_checks` | Results of the rule-based checks: `duplicate`, `line_total`, `invoice_total`, `missing_field` and `text_readable`. Each result is `pass`, `fail` or `warning`. |
| `extraction_runs` | Each AI extraction attempt: the JSON it returned, provider, model, status (`success`/`partial`/`failed`/`no_text`/`timeout`/`rate_limited`), any error and how long it took. |
| `invoice_corrections` | Audit trail of clerk corrections. The original AI value stays in `extraction_runs`. |
| `invoice_approvals` | Approver decisions (`approved`/`rejected`), each with a required note. |
| `invoice_files` | The uploaded PDF itself, compressed with PyMuPDF and stored as `BYTEA`. A CHECK constraint caps it at 1 MB. |

Constraints the database enforces:

- **Duplicates:** a partial unique index makes `(vendor_id, invoice_number)` unique among non-duplicate invoices. A re-uploaded duplicate is still saved as its own row, with `duplicate_of_invoice_id` pointing at the original. The original row is never overwritten.
- **Allowed values:** CHECK constraints limit statuses, check types and decisions to known values. They also reject negative amounts and zero or negative quantities.
- **Foreign keys:** vendors that have invoices cannot be deleted. Invoices that have approvals cannot be deleted.

## Sample data

The sample data is fictional and covers the test scenarios from the spec:

| # | Vendor | Invoice | Scenario | Status |
|---|---|---|---|---|
| 1 | Acme Office Supplies | INV-1001 | Valid invoice, all checks pass | approved |
| 2 | Acme Office Supplies | INV-1002 | **Line-total mismatch** (50 × 1.20 printed as 65.00) | discrepancy |
| 3 | Acme Office Supplies | INV-1002 | **Duplicate invoice number** for the same vendor | discrepancy |
| 4 | Nimbus Cloud Services | NCS-2026-077 | **Missing tax and total** | discrepancy |
| 5 | Nimbus Cloud Services | NCS-2026-078 | Valid, waiting for the approver | pending_approval |
| 6 | BlueRiver Logistics | BRL-5531 | **Clerk corrected** the AI-read date, then the approver rejected it with a note | rejected |
| 7 | BlueRiver Logistics | — | **Scanned or unreadable PDF**: no text, needs manual entry | uploaded |

> The `file_path` values (`uploads/invoice_000N.pdf`) are placeholder references. The sample PDFs are not included yet.

### Procurement data (purchase orders, GRNs, vendor master data)

`init_db.py` also seeds vendor master data for 7 vendors, 9 purchase orders and their goods received notes (GRNs). It does this with raw SQL from `sample_data/seed_procurement.py`. Running it again is safe: it never overwrites vendor details edited in the app. `INV-1001` is linked to `PO-7781`.

`sample_data/pdfs/procurement/` holds invoices to upload that each trigger one PO, GRN or vendor check. `manifest.json` says what each one should trigger, e.g. a price above the PO price, a short delivery, rejected goods, a bank account that differs from the vendor record, or an unverified vendor. Regenerate them with `python sample_data/create_procurement_samples.py`. The PO and vendor data both come from `sample_data/procurement_data.py`.

### Verification checks and risk score (on submit)

When a clerk submits an invoice, the backend runs these deterministic controls in `backend/agent/tools/`, using plain Python and raw SQL:

| Check | What it compares |
|---|---|
| Vendor verification | Vendor master status, plus the bank account, tax ID, email domain and name printed on the PDF |
| PO match | Invoice lines vs the linked PO: item, quantity (including earlier invoices on the same PO) and price, with a 2% tolerance |
| Three-way match | Billed quantity vs goods **accepted** (received minus rejected) on the GRNs |
| Possible duplicate | Same vendor and total within 30 days, with matching line items or a similar invoice number |
| Unusual amount or pattern | Price rises vs the last approved price, outlier totals, bursts of invoices, future dates, round lump sums |
| Document authenticity | PDF editing tools, edits after creation, incremental saves, JavaScript, embedded files |

Each result is stored with its evidence. The results add up to a 0-100 risk score with a review tier:

- **low**: standard review
- **medium**: detailed review
- **high**: escalated review

Approvers see invoices riskiest first. AI advisory checks never change the score. All thresholds are in `agent/tools/rules.py`.

### Procurement policies (RAG)

Three fictional policies live in `sample_data/policies/`: Accounts Payable, Vendor Management and Procurement. `init_db.py` loads them, splits them into numbered clauses and embeds each clause.

- **Embeddings:** a local model (`fastembed`, `BAAI/bge-small-en-v1.5`, downloaded once to `backend/.cache`). The vectors are stored as `REAL[]` in Postgres, so no pgvector extension is needed.
- **Search:** cosine similarity in Python, blended with keyword matching. Try it on the **Policies → Ask the policies** page.
- **Policy rules:** six deterministic rules in `policy_rules` enforce the machine-checkable clauses. Examples:
  - a purchase order is required above INR 10,000 (AP-POL 3.1)
  - an unverified vendor is limited to INR 25,000 (VEN-POL 2.2)
  - invoices must be under 90 days old, use an approved currency, match the agreed payment terms, and state tax above INR 5,000

  They run on every submitted invoice and cite the clause text. Auditors can change the thresholds on the Policies page.
- **Optional AI policy review:** `AI_POLICY_REVIEW_ENABLED=true` additionally asks the LLM to assess the invoice against the retrieved clauses.
  - It is advisory only: it must cite the supplied clauses, findings that contradict the invoice data are dropped, and it never adds risk points.
  - It is off by default, because small local models (such as `llama3.2:3b`) misread clauses and amounts. Enable it with a stronger model, e.g. `AI_PROVIDER=foundry`.
- **Other embedding providers:** switch with `EMBEDDING_PROVIDER=ai_provider` plus `EMBEDDING_MODEL`. After changing the model, re-index with `POST /policies/reindex`.

### Agentic review (LangGraph)

Submitting an invoice runs the review graph in `backend/agent/graph/review_graph.py`:

```
verification_agent -> compliance_agent -> risk_assessment -> orchestrator <-> tools -> finalize
   (vendor, duplicates,  (PO, three-way,    (score, tier)     (LLM: up to 3        (briefing,
    anomalies, PDF)       policy rules)                         read-only lookups)   escalation)
-> standard_review | detailed_review | escalated_review -> persist -> human approval
```

**Mandatory controls are graph nodes, not tools.** They always run, and the LLM cannot skip them or change their results.

**The orchestrator (LLM)** sees the findings and decides which lookups help the approver:

- `get_purchase_order_details`, `get_goods_received_notes`, `get_vendor_billing_history`
- `get_related_invoice`, limited to invoices the controls flagged
- `search_finance_policy`
- `escalate_for_review`, which can raise the review level with a reason but never lower it

It writes a short briefing for the approver. The briefing is cleaned up before use:

- bullet points only
- lines citing a policy clause that was never looked up are removed
- lines that leak tool calls are removed
- briefings that claim a decision are rejected

**If the LLM is disabled** (`AGENT_ORCHESTRATOR_ENABLED=false`) or fails, the graph still completes on the deterministic path with a rule-based briefing. `AGENT_MAX_TOOL_CALLS` (default 3) caps the lookups.

**High-risk invoices** (or ones the agent escalates) open an escalation. The approver's decision must include a justification of at least 30 characters (AP-POL 4.2), and the decision resolves the escalation.

**Agent trace:** every step (controls, model calls with tokens, lookups) is recorded. Approvers and auditors see it in the **Agent trace** tab.

**Speed:** with the local `llama3.2:3b`, a submission takes about 60-90 s, and briefings are useful but imperfect. A Foundry model is much faster and more accurate.

### Scanned invoices and photos (OCR)

Clerks can upload a **PDF or a photo/scan** (JPG, PNG, TIFF).

- **Images** are rotated upright from their EXIF tag, downscaled to about 200 dpi A4 and converted to PDF. Storage, viewing and extraction then work the same as for PDFs. The original image is kept for audit, and re-uploading the same photo is detected as a duplicate.
- **Reading order** (`app/services/document_reader.py`), page by page:
  1. the PDF text layer
  2. **Tesseract OCR** at 300 dpi, with word confidence; a low-confidence page is retried on a de-speckled image
  3. optionally a **vision model**, for pages whose OCR confidence is below `OCR_MIN_CONFIDENCE`
- **Stored text:** the text that was read, and how, is stored in `invoice_document_text`. The verification controls use it, so the bank account, tax ID and email checks also work on scans.
- **Photo authenticity:** for photos, the check inspects the image's EXIF data for editing software.
- **Install:** Tesseract (Windows: the UB Mannheim installer) must be on `PATH`, or set `TESSERACT_CMD`. Add languages with `OCR_LANGUAGES=eng+hin`.
- **Vision fallback:** `VISION_ENABLED=true` plus a vision model, e.g. `ollama pull qwen2.5vl:3b` and `VISION_MODEL=qwen2.5vl:3b`, or a Foundry vision deployment.
- **Test scans:** `python sample_data/create_scanned_samples.py` writes them to `sample_data/scans/` (clean scan, tilted phone photo, fax copy, PNG, sideways photo).

### Admin portal

A fourth role, **admin**, runs the portal. Demo login: `admin@example.com` / `Password@123`. **Auditors** get read-only access to the same insight pages.

| Page | What it does |
|---|---|
| Dashboard | Approved and pending spend, approvals, escalations, cycle time; spend by month and by vendor; where controls fail; risk mix; payables aging |
| Payments | Approved invoices are scheduled and paid only to the vendor's **registered** account (AP-POL 5.2), only for verified vendors, and never twice |
| Budgets | Departments, cost centers and FY budgets (April to March), shown as budget vs actual |
| Users | Create users of any role, deactivate (takes effect immediately, even for signed-in users), reset passwords. Emails are unique across all roles |
| Vendors | Read-only vendor list. Clerks maintain vendor details and approvers verify them |
| Oversight | **Audit log** of every write request and refused attempt (who, what, which record, result), plus escalations and how they were resolved |
| AI & controls | Runs, latency (p50/p95), tokens, cost and failures per task and model; **extraction accuracy** per field; editable control thresholds |

- **Budget check:** invoices are charged to a cost center, inherited from their PO or chosen by the clerk. A new `budget` check warns when an invoice would take its cost center past `budget_warning_pct` or over budget.
- **Extraction feedback:** when a clerk submits an invoice, what the AI extracted is compared with what the clerk submitted, field by field. This powers the accuracy figures.
- **Editable settings:** risk levels, PO price and quantity tolerances, the budget warning level and the minimum escalation note live in `system_settings`. Admins edit them in the portal, with bounds checked. The controls read them at run time and fall back to the code defaults.
- **Audit log:** `app/services/audit.py` records every write request through one middleware. Endpoints can add details, and passwords and bank numbers are never logged.

### Finance assistant

The **Ask the assistant** button on every page answers questions such as "Which high-risk invoices are waiting for my approval?", "Why is BRI-301 flagged?" or "How much have we spent with Bright Office Supplies?".

- **Fixed lookups only:** the model never writes SQL. It can only call a fixed set of read-only, parameterised lookups.
- **Scoped to the user:** a clerk only sees their own invoices.
- **Grounded answers:** invoice numbers in a question are looked up before the model answers, so it can't make up a reason.
- **Read-only:** requests to approve, pay or edit get a read-only reply that points to the right page, without calling the model.
- **Sources:** every answer lists the lookups it used.

## Required SQL demonstrations

```bash
psql -U postgres -d invoice_processing -f sql/queries.sql
```

This runs:

1. Invoices joined with vendors, with each invoice's latest approval status
2. Invoice totals by vendor, with pending counts
3. Discrepancy list: failed duplicate, missing-field and arithmetic checks

## Running the app (backend + frontend)

```bash
# Terminal 1: backend API on http://127.0.0.1:8000
cd backend
.venv\Scripts\activate
uvicorn app.main:app --reload       # backend/.env must define JWT_SECRET_KEY

# Terminal 2: frontend on http://localhost:5173
cd frontend
npm install
npm run dev
```

The frontend is **React + Vite + Tailwind CSS v4** and follows `DESIGN.md`. In development, Vite proxies every `/api/*` request to the backend, so the backend needs no CORS setup. If the backend runs on another address, set `VITE_BACKEND_URL` in `frontend/.env.local` (see `frontend/.env.example`). In development, the login page shows one-click demo accounts for the seeded users.

| Role | Pages |
|---|---|
| Clerk | Invoice list with status/vendor filters · Upload a PDF (optionally running AI extraction straight away) · Review and correct the extracted data, with live arithmetic checks · Submit for approval · Vendor management |
| Approver | Approval queue · Invoice detail with line items, validation checks, correction/extraction history and the AI summary · Approve or reject with a required note |
| Auditor | All submitted invoices with status tabs and CSV export · Full trail per invoice: timeline, items, checks, corrections, raw AI runs, decisions |

```
frontend/src/
  api/client.js        fetch wrapper: JWT header, FastAPI error parsing, 401 → logout
  api/endpoints.js     one function per backend endpoint (update here when the API changes)
  auth/                AuthContext (login, /auth/me, logout) and role route guards
  components/ui.jsx    design-system primitives (Button, Hero, Table, Tabs, Modal, …)
  components/invoice.jsx  shared invoice views (summary, items, checks, history timeline)
  pages/clerk|approver|auditor/
```

## Troubleshooting

- **`Connection refused` on port 5432**: the PostgreSQL service is not running. Start it (see Prerequisites).
- **`password authentication failed for user "postgres"`**: `DB_PASSWORD` in `backend/.env` does not match your local install.
- **Password contains `@` or other special characters**: no change needed. `database.py` builds the connection URL with `URL.create`, which handles them.
