# FinalCapstone_team6 — AI-Powered Invoice Processing & Approval

EY Capstone Project 06, extended into an **agentic AI** accounts-payable system. It has a React frontend, a FastAPI backend, PostgreSQL, and LangGraph agents with switchable LLM providers.

Clerks upload invoices as PDFs or as photos and scans. The AI reads them, and deterministic controls check them against purchase orders, goods receipts, the vendor master, past invoices and the company's policies. A review agent investigates the findings and briefs the approver, and invoices are routed by risk to a human who makes the decision. Admins pay approved invoices and run the portal, and auditors can trace every step.

## Contents

- [What it does](#what-it-does)
- [Prerequisites](#prerequisites) · [Setup](#setup) · [Running the app](#running-the-app) · [Testing](#testing)
- How it works: [AI provider](#ai-provider-switch) · [Checks and risk](#verification-checks-and-risk-score-on-submit) · [Policies (RAG)](#procurement-policies-rag) · [Review agent](#agentic-review-langgraph) · [OCR](#scanned-invoices-and-photos-ocr) · [Admin portal](#admin-portal) · [Assistant](#finance-assistant) · [Observability](#observability)
- [Data model](#data-model) · [Sample data](#sample-data) · [SQL demonstrations](#required-sql-demonstrations) · [Project layout](#project-layout) · [Troubleshooting](#troubleshooting)

## What it does

| Role | Main pages |
|---|---|
| **Clerk** | Upload one invoice or a whole stack (bulk upload with automatic vendor matching) as PDF, photo, DOCX, XLSX, TXT and more; AI extraction (OCR for scans); review and correct; link the PO and cost center; submit. Also maintains vendors, purchase orders and goods receipts |
| **Approver** | Approval queue sorted by risk; per invoice: checks with evidence, risk score, the agent's briefing and its trace; approve or reject (escalated invoices need a justification); verify or suspend vendors |
| **Auditor** | Every invoice's full trail (corrections, AI runs, checks, decisions, agent trace); read-only insights: dashboard, audit log, escalations, budgets, AI performance |
| **Admin** | Dashboard and analytics, payments, budgets and cost centers, users, control settings, audit log, AI observability |
| **Everyone** | The **finance assistant** (ask questions in plain language) and the **Policies** page (search the procurement policies) |

Demo logins (password `Password@123`): `anita.clerk@example.com`, `rahul.approver@example.com`, `meera.auditor@example.com`, `admin@example.com`. The login page has one-click buttons for them in development.

## Prerequisites

- **PostgreSQL 14 or later** on `localhost:5432`. On Windows, start the **postgresql-x64-16** service (`services.msc`, or `net start postgresql-x64-16` as Administrator).
- **Python 3.10 or later**, and **Node.js 18 or later** for the frontend.
- **An LLM.** The default is local: install [Ollama](https://ollama.com) and run `ollama pull llama3.2:3b`. OpenRouter or Azure AI Foundry work instead; see [AI provider](#ai-provider-switch).
- **Tesseract OCR**, for scanned invoices and photos. On Windows use the UB Mannheim installer; it must be on `PATH`, or set `TESSERACT_CMD`. Without Tesseract, PDFs with a text layer still work.
- **Internet on the first run.** `init_db.py` downloads the local embedding model, about 130 MB, once into `backend/.cache`.

## Setup

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate            # Windows   (source .venv/bin/activate on macOS/Linux)
pip install -r requirements.txt

copy .env.example .env            # Windows   (cp on macOS/Linux)
#   Edit .env: set DB_PASSWORD (team default: DB_NAME=invoice_processing, DB_PASSWORD=Admin@123)
#   and a long random JWT_SECRET_KEY (32+ characters).
#   backend/.env is the ONLY env file for the backend; all AI settings live there too.

python init_db.py                 # database, tables, migrations, all sample data
```

`init_db.py` does the following:

- creates the `invoice_processing` database if it is missing,
- creates the base tables,
- applies the raw-SQL migrations in `backend/sql/migrations/`,
- seeds users, vendors, purchase orders and goods receipts, policies, departments and budgets.

It is safe to run again.

| Command | Effect |
|---|---|
| `python init_db.py` | Creates anything missing; inserts sample data only into empty tables. Never overwrites data edited in the app |
| `python init_db.py --reset` | **Deletes all tables and data**, then rebuilds everything |
| `python init_db.py --no-seed` | Tables and migrations only, no sample data |
| `python migrate.py` | After pulling new code: applies only new migrations (`--status` lists them) |
| `python migrate_uploads_to_db.py` | Once, after migration 010: moves old files from `backend/uploads/` into the database and deletes the folder (`--dry-run` to preview) |

Never edit a migration that has already been shared. Add a new numbered file instead.

## Running the app

```bash
# Terminal 1: backend API on http://127.0.0.1:8000  (interactive docs at /docs)
cd backend
.venv\Scripts\activate
uvicorn app.main:app --reload

# Terminal 2: frontend on http://localhost:5173
cd frontend
npm install
npm run dev
```

In development, Vite proxies every `/api/*` request to the backend, so no CORS setup is needed. If the backend runs elsewhere, set `VITE_BACKEND_URL` in `frontend/.env.local` (see `frontend/.env.example`).

## Testing

```bash
cd backend
pytest              # ~390 unit tests: no database or AI needed, ~20 s
pytest e2e_tests    # 27 end-to-end tests against a real PostgreSQL database, ~30 s
```

**Unit tests** (`tests/`) replace the database with a fake connection. They cover every router, control, the review graph (with a scripted model), RAG, OCR, the assistant and the admin backend.

**End-to-end tests** (`e2e_tests/`):

- **Their own database:** they build a separate database, `invoice_processing_e2e`, which is dropped and rebuilt each run. Your development database is never touched.
- **Real pipeline:** they run real invoices through the real API, migrations, seeds, controls, OCR, policy search, payments and audit log. Only the LLM is replaced, by a stand-in that returns each sample invoice's known values, so results are repeatable.
- **Coverage:** the full upload → extraction → checks → approval → payment path, every control's scenario, escalation, scanned photos, settings, the permission matrix and analytics.
- **Cleanup:** uploaded files are deleted afterwards.

The scanned-photo test needs Tesseract and is skipped without it.

---

## How it works

### AI provider switch

Pick the LLM in `backend/.env` without code changes:

```
AI_PROVIDER=local        # local (Ollama / LM Studio, no key) | openrouter | foundry (Azure AI Foundry)
```

All three speak the OpenAI chat-completions protocol, so `agent/client.py` and the LangChain factory `agent/llm.py` only switch the URL, model and auth header.

For Foundry, set `FOUNDRY_ENDPOINT`, `FOUNDRY_API_KEY` and `FOUNDRY_MODEL` (your deployment name). Use the v1 endpoint `https://<resource>.openai.azure.com/openai/v1`, or a deployment URL together with `FOUNDRY_API_VERSION`. See `.env.example`.

### Procurement data (purchase orders, GRNs, vendor master data)

- **Purchase orders and goods received notes (GRNs):** clerks record them. A goods receipt can never accept more than was ordered, and the PO's status follows its receipts.
- **Vendor master records** hold the address, email domain, payment terms and bank account.
  - Only the account's last 4 digits and a keyed hash are stored.
  - Approvers verify or suspend vendors, and changing a vendor's bank account sets it back to unverified.
- **PO numbers on invoices:** the AI reads the PO number printed on an invoice and links that vendor's matching PO automatically.
- **Demo data:** `sample_data/procurement_data.py` drives both the seed (7 vendors, 9 POs with GRNs) and the test invoices in `sample_data/pdfs/procurement/`. Each test invoice triggers one check; `manifest.json` says which.

### Verification checks and risk score (on submit)

On submission, these deterministic controls run in `backend/agent/tools/`, using plain Python and raw SQL:

| Check | What it compares |
|---|---|
| Vendor verification | Vendor master status, plus the bank account, tax ID, email domain and name printed on the document |
| PO match | Invoice lines vs the linked PO: item, quantity (including earlier invoices on the same PO) and price, within the price tolerance |
| Three-way match | Billed quantity vs goods **accepted** (received minus rejected) |
| Possible duplicate | Same vendor and total within 30 days, with matching line items or a similar invoice number (exact duplicates are caught separately) |
| Unusual amount or pattern | Price rises vs the last approved price, outlier totals, bursts of invoices, future dates, round lump sums |
| Document authenticity | PDF editing tools, edits after creation, incremental saves, JavaScript, embedded files; EXIF editing software for photos |
| Policy rules | The machine-checkable policy clauses, each citing its clause ([below](#procurement-policies-rag)) |
| Budget | Whether the invoice takes its cost center past its budget |
| Basic checks | Missing fields, line totals, invoice total, exact duplicate, readable text |

Each result is stored with its evidence. The results add up to a **0-100 risk score**:

- **low:** standard review
- **medium:** detailed review
- **high:** escalated review

Some findings always mean high risk: a bank account mismatch, a suspended vendor, or an exact duplicate.

AI advisory checks never change the score. Thresholds are admin-editable settings (risk levels, tolerances, budget warning); the defaults are in `agent/tools/rules.py`.

### Procurement policies (RAG)

Three fictional policies live in `sample_data/policies/`: Accounts Payable, Vendor Management and Procurement. They are split into 36 numbered clauses and embedded.

- **Embeddings:** a local model (`fastembed`, `BAAI/bge-small-en-v1.5`, no API key), stored as `REAL[]` in Postgres. No pgvector extension is needed.
- **Search:** cosine similarity in Python, blended with keyword matching. Try it on **Policies → Ask the policies**.
- **Policy rules:** six deterministic rules in `policy_rules` enforce the machine-checkable clauses:
  - a PO is required above INR 10,000 (AP-POL 3.1)
  - an unverified vendor is limited to INR 25,000 (VEN-POL 2.2)
  - invoices must be under 90 days old, use an approved currency, match the agreed payment terms, and state tax above INR 5,000

  Every finding cites its clause text. Auditors tune the thresholds on the Policies page.
- **Optional AI policy review:** `AI_POLICY_REVIEW_ENABLED=true` also asks the LLM to assess the invoice against the retrieved clauses.
  - It is advisory and must cite the supplied clauses. Findings that contradict the invoice data are dropped, and it never scores risk.
  - It is off by default, because small local models misread clauses and amounts. Enable it with a strong model.
- **Other embedding models:** `EMBEDDING_PROVIDER=ai_provider` plus `EMBEDDING_MODEL` uses the active AI provider's embeddings. Re-index afterwards with `POST /policies/reindex`.

### Agentic review (LangGraph)

Submitting an invoice runs the review graph in `backend/agent/graph/review_graph.py`:

```
verification_agent -> compliance_agent -> risk_assessment -> orchestrator <-> tools -> finalize
  (vendor, duplicates,  (PO, three-way,    (score, tier)     (LLM: up to 3        (briefing,
   anomalies, document)  policy, budget)                      read-only lookups)   escalation)
-> standard_review | detailed_review | escalated_review -> persist -> human approval
```

- **Mandatory controls are graph nodes, not tools.** They always run, and the LLM cannot skip them or change their results.
- **The orchestrator (LLM)** chooses lookups that help the approver, and is only offered the ones that apply to the invoice:
  - `get_purchase_order_details`, `get_goods_received_notes`, `get_vendor_billing_history`
  - `get_related_invoice`, limited to invoices the controls flagged
  - `search_finance_policy`
  - `escalate_for_review`, which can raise the review level but never lower it
- **The briefing** it writes for the approver is cleaned before use:
  - bullet points only
  - lines citing an unlooked-up clause or leaking tool calls are removed
  - briefings that claim a decision are rejected
- **If the LLM is off** (`AGENT_ORCHESTRATOR_ENABLED=false`) **or fails,** the graph still completes with a rule-based briefing.
- **Escalated invoices** need an approver justification of at least `min_escalation_note` characters (default 30, AP-POL 4.2), and the decision resolves the escalation.
- **Agent trace:** every step (controls, model calls with tokens, lookups) is shown in the **Agent trace** tab for approvers and auditors.
- **Speed:** with the local `llama3.2:3b`, a submission takes about 35-90 s, and briefings are useful but imperfect. A Foundry model is faster and more accurate.

### File formats and storage

Accepted (`app/services/document_converter.py`): **PDF**, images (**JPG, PNG, TIFF, BMP, GIF, WEBP**), **DOCX, ODT, XLSX, RTF, TXT, CSV, HTML**. The format is checked from the file's bytes, not just its extension. Old binary **.doc / .xls are rejected** with a message to save as DOCX/XLSX or PDF.

Every upload is converted to a PDF for viewing and extraction. Office and text files become PDFs with a real text layer, so they never need OCR. **Both the original file and the PDF are stored in the database** (`invoice_original_files.file_data`, `invoice_files`); nothing is written to disk.

### Bulk upload and automatic vendor matching

`/clerk/bulk`: drop many files or a whole folder (up to `BULK_MAX_FILES_PER_BATCH`, 10 MB each).

- **Batching so nothing overloads:** the browser sends 5 files per request, 2 requests at a time. The API only stores the bytes (`upload_batch_items`, a database-backed queue). A background worker (`app/services/bulk_upload.py`) processes them with two separate limits: `BULK_WORKERS` documents at a time for conversion and OCR (CPU-bound), and `BULK_LLM_CONCURRENCY` model calls at a time. A local Ollama model on CPU answers one request at a time, so keep it at **1** locally and raise it to 4–8 on Foundry or OpenRouter. Rows are claimed with `FOR UPDATE SKIP LOCKED`, and rows left half-processed by a restart are re-queued.
- **Per file:** read (text layer / OCR) → AI extraction, which also returns the seller's name, address, email, phone and tax ID → vendor matching → `ready`, `needs_vendor`, `duplicate` or `failed`.
- **Vendor matching** (`agent/vendor_match/`), cheapest and most reliable first:
  1. **Direct SQL lookups, no AI:** tax ID, bank account (keyed hash), PO number, email domain, phone, fuzzy company name. If exactly one vendor holds a strong identifier (tax ID, bank or PO) and nothing points elsewhere, it is assigned straight away.
  2. **LangGraph vendor agent**, only when that doesn't settle it (name-only hits, conflicting identifiers): the model chooses among `search_vendors_by_name`, `lookup_vendor_by_tax_id`, `lookup_vendor_by_email_domain`, `find_vendor_by_po_number`, `check_bank_account_on_document`, `get_vendor_profile` and `compare_invoice_items_with_vendor`, within `VENDOR_AGENT_MAX_TOOL_CALLS`. It can only pick a vendor that a tool returned, bank numbers never reach the model, and a name-only choice is capped at 80% confidence.
  3. If the agent is off or fails, the deterministic ranking decides.
- **What the clerk sees:** the matched vendor with its evidence, **other existing vendors the invoice might belong to** (ranked, with reasons, one-click "Use this"), the agent's tool trace, and for unknown vendors a **prefilled, editable "create vendor" form**. Files from the same unknown vendor share one suggestion. Vendors created this way start as `unverified` until an approver verifies them.
- **Confirm** turns `ready` files into invoices at status `extracted`, reusing the text and extraction already done. The normal review → submit → approval flow follows.
- The single upload page works the same way when the vendor is left blank.

### Scanned invoices and photos (OCR)

Clerks can upload a **PDF or a photo/scan** (JPG, PNG, TIFF, BMP, GIF, WEBP).

- **Images** are rotated upright from their EXIF tag, downscaled to about 200 dpi A4 and converted to PDF. Storage, viewing and extraction then work the same as for PDFs. The original image is kept, and re-uploading the same photo is detected as a duplicate.
- **Reading order** (`app/services/document_reader.py`), page by page:
  1. the PDF text layer
  2. **Tesseract OCR** at 300 dpi, after deskewing and erasing table borders (`app/services/image_cleanup.py`), with word confidence; a low-confidence page is retried on a de-speckled image
  3. optionally a **vision model** for pages OCR cannot read: `VISION_ENABLED=true` plus `VISION_MODEL`, e.g. `ollama pull qwen2.5vl:3b`

  Erasing borders matters because Tesseract otherwise drops quantities from table rows.
- **Stored text:** the text that was read, and how, is stored in `invoice_document_text`. The bank account, tax ID and email checks therefore also work on scans.
- **What the clerk sees:** how the text was read and its confidence, with a warning when a scan was hard to read.
- **Test scans:** `python sample_data/create_scanned_samples.py` writes them to `sample_data/scans/` (clean scan, tilted phone photo, fax copy, PNG, sideways photo).

### Admin portal

| Page | What it does |
|---|---|
| Dashboard | Approved and pending spend, approvals, escalations, cycle time; spend by month and vendor; where controls fail; risk mix; payables aging |
| Payments | Approved invoices are scheduled and paid only to the vendor's **registered** account (AP-POL 5.2), only for verified vendors, and never twice |
| Budgets | Departments, cost centers and fiscal-year budgets (April to March), budget vs actual |
| Users | Create users of any role, deactivate (takes effect immediately, even for signed-in users), reset passwords. Emails are unique across roles |
| Vendors | Read-only. Clerks maintain vendor details and approvers verify them (segregation of duties) |
| Oversight | **Audit log** of every write request and refused attempt; escalations and how they were resolved |
| AI & controls | AI observability, extraction accuracy, editable control thresholds |

Auditors see the insight pages read-only.

- **Cost centers:** invoices are charged to a cost center, taken from their PO or chosen by the clerk.
- **Extraction feedback:** on submission, the AI's extracted values are compared with what the clerk submitted, field by field. This powers the accuracy figures.

### Finance assistant

The **Ask the assistant** button on every page answers questions such as "Which high-risk invoices are waiting for my approval?", "Why is BRI-301 flagged?" or "How much have we spent with Bright Office Supplies?".

- **Fixed lookups only:** the model never writes SQL. It can only call fixed, read-only, parameterised lookups (`agent/assistant.py`).
- **Scoped to the user:** a clerk only sees their own invoices.
- **Grounded answers:** invoice numbers in a question are looked up before the model answers.
- **Read-only:** requests to approve, pay or edit get a read-only reply without calling the model.
- **Sources:** every answer lists the lookups it used.

### Observability

- **`agent_runs` / `agent_steps`:** every LLM call and tool call is recorded with tokens, latency, cost and status (never prompts or invoice contents). The trace survives even if a business transaction is rolled back.
- **Audit log:** `app/services/audit.py` writes every write request to `audit_log` through one middleware. Passwords and bank numbers are never logged.
- **AI & controls page:** shows runs, p50/p95 latency, tokens, cost and failures per task and model.
- **Cost:** set `AI_COST_INPUT_PER_1M_TOKENS` / `AI_COST_OUTPUT_PER_1M_TOKENS` for a paid provider.

---

## Data model

The original tables are created by `models.py`. Everything added since lives in numbered raw-SQL migrations (`backend/sql/migrations/`).

```
vendors 1──* invoices 1──* invoice_items / invoice_checks / extraction_runs / invoice_corrections / invoice_approvals
   │            │  1──1 invoice_files (compressed PDF) · invoice_original_files (upload on disk) · invoice_document_text
   │            │  *──1 purchase_orders 1──* purchase_order_items ──* grn_items *──1 goods_received_notes
   │            │  *──1 cost_centers *──1 departments;  budgets per cost center + fiscal year
   │            └─ risk_assessments · escalations · payments · extraction_feedback
   └─ bank account as last4 + keyed hash, verification status
policy_documents 1──* policy_chunks (embeddings);  policy_rules
clerks / approvers / auditors / admins (app_users view) · audit_log · agent_runs 1──* agent_steps
system_settings · assistant_messages · schema_migrations
```

| Migration | Adds |
|---|---|
| 001 | `agent_runs`, `agent_steps` (AI observability) |
| 002 | Vendor master data, `purchase_orders`, `goods_received_notes`, invoice ↔ PO link, `po_item_receipts` view |
| 003 | New check types, check evidence and source, invoice risk columns, `risk_assessments` |
| 004 | Telemetry no longer locks invoice rows (fix) |
| 005 | `policy_documents`, `policy_chunks`, `policy_rules` |
| 006 | Agent briefing and investigations, `escalations` |
| 007 | `source_type`, `invoice_document_text`, how each extraction's text was read |
| 008 | `admins`, `app_users`, departments, cost centers, budgets, payments, `system_settings`, `audit_log`, `extraction_feedback`, `assistant_messages` |
| 009 | `budget` check type |

What the database itself enforces:

- **Unique invoices:** `(vendor_id, invoice_number)` is unique among non-duplicate invoices.
- **Valid values:** CHECK constraints cover statuses, check types, amounts and quantities.
- **No deletions with history:** vendors with invoices and invoices with approvals or payments cannot be deleted.
- **Payments:** a payment is paid exactly when it has a paid date.
- **Goods receipts:** rejected quantities never exceed received quantities.

## Sample data

All of it is fictional. The base sample invoices cover the spec's test scenarios:

| # | Vendor | Invoice | Scenario | Status |
|---|---|---|---|---|
| 1 | Acme Office Supplies | INV-1001 | Valid invoice, matched to PO-7781 | approved |
| 2 | Acme Office Supplies | INV-1002 | **Line-total mismatch** (50 × 1.20 printed as 65.00) | discrepancy |
| 3 | Acme Office Supplies | INV-1002 | **Duplicate invoice number** for the same vendor | discrepancy |
| 4 | Nimbus Cloud Services | NCS-2026-077 | **Missing tax and total** | discrepancy |
| 5 | Nimbus Cloud Services | NCS-2026-078 | Valid, waiting for the approver | pending_approval |
| 6 | BlueRiver Logistics | BRL-5531 | **Clerk corrected** the AI-read date, then the approver rejected it | rejected |
| 7 | BlueRiver Logistics | — | **Unreadable PDF**: no text, needs manual entry | uploaded |

Their `file_path` values are placeholders; no PDFs exist for these seed invoices.

Files you can upload yourself:

- `sample_data/pdfs/`: the spec's test invoices
- `sample_data/pdfs/procurement/`: one invoice per check
- `sample_data/scans/`: photos and scans for OCR

## Required SQL demonstrations

```bash
psql -U postgres -d invoice_processing -f sql/queries.sql
```

This runs:

1. Invoices with vendors and each invoice's latest approval status
2. Invoice totals by vendor, with pending counts
3. A discrepancy list: failed duplicate, missing-field and arithmetic checks

## Project layout

```
backend/
  app/main.py              FastAPI app (+ audit middleware)
  app/routers/             invoices, approvals, auditors, vendors, purchase_orders, grns,
                           policies, admin, analytics, assistant, auth (all raw SQL)
  app/services/            pdf storage, document reader (OCR), image clean-up, procurement,
                           audit log, settings store, extraction feedback
  agent/                   client.py + llm.py (provider switch), telemetry, extraction
  agent/tools/             deterministic controls and risk scoring
  agent/graph/             LangGraph review graph and investigation tools
  agent/rag/               policy chunking, embeddings, search
  agent/assistant.py       finance assistant
  sql/migrations/          numbered raw-SQL migrations;   migrate.py applies them
  sample_data/             seeds, sample invoices, scans, policies, generators
  tests/  e2e_tests/       unit tests;  end-to-end tests (own database)
  init_db.py  database.py  models.py
frontend/src/
  api/                     fetch client and one function per endpoint
  auth/                    login context and role guards
  components/              ui, invoice, agent (briefing/trace), charts, assistant drawer
  pages/clerk|approver|auditor|procurement|policies|admin/
```

## Troubleshooting

- **`Connection refused` on port 5432:** PostgreSQL isn't running; start it (see Prerequisites).
- **`password authentication failed for user "postgres"`:** `DB_PASSWORD` in `backend/.env` doesn't match your install. A password with special characters such as `@` is fine.
- **AI extraction fails with "AI provider is unreachable":** start Ollama (or check your `AI_PROVIDER` settings). The invoice is kept, and the clerk can enter it manually.
- **Scans come back as "No readable text":** Tesseract isn't installed or isn't on `PATH`; set `TESSERACT_CMD` to `tesseract.exe`.
- **`init_db.py` prints "Seeding procurement policies... skipped":** the embedding model couldn't be downloaded (are you offline?). Run `python sample_data/seed_policies.py` later.
- **Submitting an invoice takes about a minute:** that's the local 3B model in the review agent. Set `AGENT_ORCHESTRATOR_ENABLED=false` for rule-based briefings only, or use a faster provider.
- **Policy search says "re-index the policies":** the embedding model changed. Call `POST /policies/reindex` as an auditor.
