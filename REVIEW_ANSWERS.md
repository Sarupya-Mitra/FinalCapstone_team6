# Answers to the Hard Review Questions

Each answer matches the question with the same number in `REVIEW_QUESTIONS.md`.
How to use them: **defend what is a real design decision, show what has been fixed, and admit openly what is still a gap.** Each open gap comes with the fix. Panels respect "we know, and here is the plan" much more than bluffing.

Labels used below:
- **[Fixed]**: was a gap in the first review and is now built. Say so and point to the code.
- **[Partly fixed]**: real progress, but part of the criticism still holds.
- **[Defend]**: a deliberate decision you can stand behind.
- **[Admit + fix]**: still a gap; say so, then give the fix.

---

## What changed since the first review (say this up front if asked)

| Area | Before | Now |
|---|---|---|
| Procurement | No PO or GRN tables; no 3-way match | POs, GRNs, PO match and 3-way match with admin-set tolerances, PO auto-linking, budget check |
| Reading documents | PDF text layer only | Text layer → Tesseract OCR → optional vision model; photos, DOCX, XLSX, TXT etc. converted to PDF |
| File storage | Originals on the API server's disk | Original and compressed copy both in PostgreSQL; nothing on disk |
| AI | One extraction call to a free model | LangGraph review graph (fixed controls → agent loop → risk routing), vendor-matching agent, RAG policy search, read-only assistant |
| AI provider | Free OpenRouter model | `AI_PROVIDER` switch: local (Ollama), OpenRouter or Azure AI Foundry (gpt-4.1, used now) |
| Volume | One invoice at a time, synchronous | Bulk upload (up to 200 files): database queue, worker threads, AI concurrency limit, 429 back-off |
| Risk | Pass/fail checks only | Risk score 0–100 → standard / detailed / escalated review; escalations need a written note |
| Roles | Clerk, approver, auditor | + admin (users, organisation, budgets, payments, settings, audit log) |
| Schema changes | `init_db --reset` only | 12 numbered SQL migrations tracked in `schema_migrations` (`migrate.py`) |
| Tests | Backend unit tests | 488 backend tests, including end-to-end tests of the invoice lifecycle and bulk upload |

---

## Part A: Database architecture

**1. ORM, migrations and raw SQL.** [Partly fixed]
`models.py` creates the original base tables. Everything since is a numbered raw-SQL migration in `backend/sql/migrations/` (001–012), applied by `migrate.py` and recorded in `schema_migrations`, with tests in `tests/test_migrate.py`. The routers use raw parameterised SQL (`%s` placeholders, so no SQL injection). **The source of truth is "base tables from `models.py` + the migrations in order".** The weakness: two places define the schema. The fix is to freeze `models.py` into a `000_base.sql` migration so SQL migrations become the only source.

**2. No connection pool.** [Admit + fix]
Still true: each request opens its own connection, and authenticated requests open two. Fine for a demo; it breaks at a few hundred concurrent users (PostgreSQL's default `max_connections` is 100). The fix is small: a `psycopg2.pool.ThreadedConnectionPool` created at startup and used by `get_connection_db()`, with PgBouncer in production, and loading the user on the same connection as the request.

**3. Separate user tables.** [Admit + fix]
Still four tables (`clerks`, `approvers`, `auditors`, `admins`). It works when each person has exactly one role, but it can't give one person two roles or stop the same email appearing twice. The right model is `users` (unique email) plus `user_roles`. It is mechanical to change because every role check already goes through `require_role()`. The admin portal now manages users of all four roles from one screen, so the UI already behaves as if there were one users table.

**4. Separation of duties between accounts.** [Admit + fix]
Not enforced. Clerk and approver are separate accounts in separate tables, and nothing links them to one real person. With one `users` table (answer 3), add a check in the approval endpoint, ideally also a trigger: the approver must not be the uploader or any clerk who corrected the invoice. See also question 52, which is the bigger version of this gap.

**5. Two copies of each upload.** [Defend]
Each copy has a separate job:
- `invoice_original_files.file_data` is the **evidential copy**: the exact bytes received (PDF, photo, DOCX…). Compression rewrites images, so for legal purposes you keep the original, and its SHA-256 proves it hasn't changed.
- `invoice_files` is the **viewing copy**: always a PDF, compressed to at most 1 MB, served to the PDF viewer.
- `invoices.file_path` is now just a reference (`db://invoice_files/<uuid>.pdf`).
Both rows store the hash of the *original*, so either one can find a duplicate upload. If they ever differ, **the original plus its hash is the truth**.

**6. Why BYTEA?** [Defend for now, admit for scale]
One backup, one transaction, no orphaned files, and an invoice can never exist without its document. At 5,000 invoices a month and about 300 KB each that is roughly 18 GB a year (more with originals): manageable, but backups and restores get slower. The production design: object storage (S3 / Azure Blob) with WORM retention, and the database keeps only the key, size and SHA-256. Storage is isolated in `app/services/pdf_storage.py`, so that is a contained change.

**7. Where originals live.** [Fixed]
Nothing is written to disk any more (migration `010_files_in_database.sql`). Old files were moved in with `migrate_uploads_to_db.py`. Any number of API servers can run behind a load balancer, and a container restart loses nothing.

**8. Duplicate detection.** [Partly fixed]
Four layers now:
1. **Same file**: SHA-256 check at upload, under an advisory lock so two simultaneous uploads of the same file can't both get in (`invoice_intake.create_invoice`).
2. **Same number**: the partial unique index, and a lookup by vendor + invoice number during extraction that marks the new one as a duplicate.
3. **Near-duplicates**: `agent/tools/duplicates.py` compares *normalised* invoice numbers (so "INV-001" = "inv 001") with a similarity score, and flags a re-billed invoice with the same normalised number and total.
4. **Semantic duplicates**: same vendor, same total, overlapping items, close dates (a re-issued invoice with a new number).
Still open: the database index itself is on the raw string. The fix is a generated `invoice_number_norm` column with the unique index on that.

**9. CASCADE deletes the trail.** [Partly fixed]
Approvals and payments use `ON DELETE RESTRICT`, so an invoice that was decided or paid cannot be deleted. A separate `audit_log` table records every write API call (who, what, when, which record), and it is not linked by a cascading key. But items, checks, extraction runs and corrections still cascade. The fix: `RESTRICT` everywhere, soft delete (`deleted_at`, `deleted_by`), and revoke `DELETE` on `invoices` from the app's database role. There is no delete-invoice endpoint in the API today, so this only matters for someone with direct database access.

**10. Append-only isn't enforced.** [Admit + fix]
Still enforced by the code only. The fixes, cheapest first: (1) run the app as a database role with only `INSERT` and `SELECT` on `invoice_approvals`, `invoice_corrections`, `extraction_runs` and `audit_log`; (2) a `BEFORE UPDATE OR DELETE` trigger that raises an error; (3) a hash chain (`prev_hash`) for tamper evidence. GRNs follow the same rule in the code: they can't be edited, and corrections are a new GRN.

**11. Untyped corrections.** [Partly fixed]
`invoice_corrections` is unchanged, but there is now a typed companion: `extraction_feedback` stores, per field, the AI's value against the value the clerk submitted, and whether they matched. That powers `/analytics/extraction-accuracy`. For line items and numeric queries, the fix is still `item_id`, a CHECK-limited `field_name` and JSONB values.

**12. No transition rules in the database.** [Admit + fix]
The endpoints enforce transitions. For example, the approval endpoint locks the row `FOR UPDATE` and requires `pending_approval`, and GRNs can only be recorded against `open` or `partially_received` POs. The database does not. The fix is an `allowed_transitions` table plus a trigger on `invoices.status`.

**13. 3-way matching.** [Fixed]
Built in migration `002_procurement.sql`: `purchase_orders`, `purchase_order_items`, `goods_received_notes`, `grn_items`, and the `po_item_receipts` view (ordered / received / accepted per PO line). Two checks run on every submitted invoice (`agent/tools/matching.py`):
- **PO match**: same vendor and currency, PO not cancelled, every invoice line is on the PO, unit price within the price tolerance (default 2%), quantity billed (including earlier invoices on the same PO) within the quantity ordered.
- **3-way match**: fails if nothing was received; quantity billed must not exceed quantity **accepted** (received − rejected).
Tolerances are admin settings. An invoice links to its PO automatically by the printed PO number, or by matching its items when no number is printed (question 55). A budget check against the cost center was also added.

**14. Currency and tax.** [Partly fixed]
`invoice_adjustments` (migration 012) now stores the tax breakdown as separate lines (CGST, SGST, IGST, VAT, cess…), discounts (including TDS withheld) and charges (freight, packing, round-off). The net total is checked as subtotal − discounts + charges + tax. Still missing: GSTIN state-code validation of the CGST+SGST vs IGST split, and an `fx_rates` table for reporting in one base currency.

**15. Delegation of authority.** [Partly fixed]
Invoices are no longer all treated the same. The risk score routes each one to **standard, detailed or escalated** review. An escalated invoice needs a written justification (at least 30 characters by default, an admin setting), and admins see all escalations. Still missing: amount-based limits per approver and multi-level approval chains. The fix is `approval_rules(min_amount, max_amount, required_level)` plus a `level` column on `invoice_approvals`.

**16. No tenant id.** [Admit + fix]
Still one company. Add `company_id` to the master and transaction tables plus PostgreSQL Row-Level Security. It must be done before a second client.

**17. Schema changes in production.** [Fixed, with one gap]
Plain `python init_db.py` (no `--reset`) creates any missing tables and applies only new migrations, keeping data. Migrations are numbered, idempotent (`IF NOT EXISTS`), recorded in `schema_migrations`, and tested. Remaining gap: `--reset` should refuse to run when `ENV=production`.

**18. Versioning extraction output.** [Partly fixed]
Each run records `provider`, `model_name`, `text_source` (text layer / OCR / vision), `text_confidence` and duration. Still missing: `prompt_version` and `schema_version`. Old runs are never rewritten, so readers branch on those versions.

**19. Retention.** [Admit + fix]
Not built. Indian law needs at least 8 years. Plan: partition the invoice tables by year, move old partitions to cheaper storage, WORM retention on stored documents, and a `legal_hold` flag that blocks archiving.

## Part B: Backend, security and AI

**20. Deactivated users.** [Fixed]
`get_current_user` now checks `is_active` on every request (`app/routers/auth.py`), so a deactivated user is locked out **immediately**, even with a valid token. Admins activate and deactivate users from the admin portal. For revoking one specific token, add a `token_version` claim.

**21. Token in localStorage.** [Admit + fix]
Still a known trade-off (`frontend/src/api/client.js`). The production fix: a short-lived access token in memory, a refresh token in an `HttpOnly; Secure; SameSite=Strict` cookie, and a strict Content-Security-Policy.

**22. Login hardening.** [Admit + fix]
Passwords are hashed with Argon2, and admins can reset passwords. Still missing: login rate limiting, lockout, password policy, and SSO (Azure AD / Okta via OIDC), which also brings MFA.

**23. Where invoice data goes.** [Partly fixed]
The free model is gone. `AI_PROVIDER` selects the backend: `foundry` (Azure AI Foundry, gpt-4.1, used now), `openrouter`, or `local` (Ollama / LM Studio, so **no data leaves the network**). Azure OpenAI does not train on customer data and can run in the client's region, which covers most DPDP / data-residency concerns with a signed DPA. Exposure is also limited: only text is sent, banking details are redacted first, input is capped (`AI_MAX_INPUT_CHARS`), and the vendor agent never sees bank numbers.

**24. Regex redaction.** [Admit, and limit the damage]
Still regex, still a risk-reducer rather than a guarantee. The real answer is answer 23: use the client-region Azure deployment or a local model, so the data never leaves your control. Account numbers are checked against the vendor master by code, not by the LLM, so the AI never needs them.

**25. Rate limits.** [Fixed for the demo scale]
- **429 handling**: retries with back-off that honours `retry-after` (`agent/client.py`, `agent/llm.py`; `AI_RATE_LIMIT_RETRIES`).
- **Bulk upload queue**: files are stored as `queued` rows and processed by background workers. A semaphore (`BULK_LLM_CONCURRENCY`) caps simultaneous AI calls, which keeps us under the 30k tokens-per-minute cap.
- **Graceful failure**: if extraction fails, the clerk enters the data by hand. If the review agent fails, the mandatory controls still run and a rule-based briefing replaces the AI one (`briefing_source = 'rule'`).
For 3,000 invoices at month-end: a higher-TPM deployment and more workers. The queue design already handles it.

**26. Scans and photos.** [Fixed]
`app/services/document_reader.py` reads in three stages: (1) the PDF text layer, (2) **Tesseract OCR** at 300 dpi after image clean-up, with per-word confidence, (3) an optional **vision model** for pages whose OCR confidence is too low (`VISION_ENABLED`, off in the demo configuration). Photos, scans, DOCX, ODT, RTF, XLSX, TXT, CSV and HTML are converted to PDF on upload. How each document was read, and the OCR confidence, are stored in `invoice_document_text` and used by the controls.

**27. Synchronous extraction.** [Partly fixed]
Bulk upload is fully asynchronous: the upload returns at once, the worker processes the queue, and the UI shows each file's stage. A single upload still extracts inside the request. The fix is to route single uploads through the same queue.

**28. Accuracy numbers.** [Partly fixed]
Two sources now:
- **In production**: `extraction_feedback` compares each AI-extracted field with what the clerk finally submitted, and `/analytics/extraction-accuracy` reports it, so accuracy is measured continuously on real invoices.
- **Labelled set**: 99 generated bulk invoices with known expected values (`sample_data/pdfs/bulk/manifest.json`), plus 5 scans.
**Before the presentation, run the set and quote the real number. Don't invent one.**

**29. Prompt injection.** [Defend]
Several layers, so an injected instruction can't change an outcome:
1. Prompts tell the model that invoice text is **untrusted data**, not instructions (`agent/prompts.py`, `agent/graph/prompts.py`).
2. The **mandatory controls are graph nodes, not tools**: the LLM can't skip them or change their results. The agent may **escalate** an invoice but never lower its risk.
3. AI output is **sanitised and validated** (finite non-negative numbers, ISO dates, capped lengths, Pydantic schema).
4. **All arithmetic is recomputed by code**, so an injected "total = 10" fails the totals check.
5. A human clerk verifies and a human approver decides.

**30. A large router.** [Partly fixed]
A service layer now exists (`app/services/`: intake, procurement, bulk upload, document reading, storage, adjustments, settings, audit), and every control is a separate function in `agent/tools/`, unit-tested without a database. `invoices.py` is still about 1,800 lines. The next step is moving the submit and review logic into services.

## Part C: Frontend

**31. The BMW design file.** [Admit + fix — do this before the presentation]
`DESIGN.md` is still named "BMW-design-analysis" and mentions BMW about 40 times. The app itself uses its own tokens, but the file is in the repository. Rename it, strip the brand references, and describe our own palette. That takes ten minutes, and it removes an easy attack.

**32. No TypeScript or frontend tests.** [Admit + fix]
Still true for the frontend. The backend has 488 tests, including end-to-end lifecycle tests (`backend/e2e_tests/`). The fix: generate a typed client from FastAPI's `/openapi.json`, add Vitest for components and Playwright for the four role flows.

**33. Clerk throughput.** [Partly fixed]
**Bulk upload** is the big change: drop many files or a whole folder (up to 200 per batch). The system reads them, extracts the data, matches the vendor and links the PO, and the clerk only confirms. The PDF viewer sits beside the form on the review page. Still to do: keyboard shortcuts, and measuring "seconds per invoice" for the demo.

**34. Accessibility.** [Admit + fix]
Not formally tested. Plan: axe-core in CI, a keyboard-only pass, an NVDA screen-reader pass, and contrast checks on the colour tokens.

**35. Search at scale.** [Partly fixed]
The admin dashboard and analytics endpoints (spend by vendor and month, cycle time, exceptions, risk, aging, AI usage, extraction accuracy) now give summaries without paging. The assistant can also search invoices by vendor, status, amount and date. Still missing for auditors: keyset pagination, full search and sorting on the list pages, and **CSV/Excel export**, which auditors need.

**36. Token expiry mid-edit.** [Admit + fix]
Unchanged: a 401 logs the user out and unsaved edits are lost. The fix: a silent refresh token (answer 21) and a draft autosave.

**37. Long-running AI in the UI.** [Partly fixed]
For bulk upload the status is stored in the database, so the clerk can leave and come back. Each file shows its stage (queued → extracting → matching → ready, or needs vendor / duplicate / failed). For a single upload the button shows a loading state while it waits. Moving single uploads onto the queue (answer 27) fixes the rest.

**38. Explainability for the approver.** [Fixed, mostly]
The approver now sees the **risk score and level, with the factors that produced it**, an **AI briefing** written for them, every check with its evidence, the clerk's corrections and note, the PO / GRN match results, any escalation and its reason, and the **agent trace** (which investigations the agent ran). Still missing: highlighting on the PDF where each value came from. OCR already stores word positions, so this is the natural next step.

## Part D: Client and business questions

**39. Why not buy SAP Concur, Coupa, Tipalti, Basware…?**
Give an honest, segmented answer:
- **A large enterprise already on SAP or Coupa should use their AP module.** Say so.
- **This is for the mid-size market** on Tally, Zoho or Excel, processing hundreds to a few thousand invoices a month. Enterprise suites cost too much for them, and plain OCR services are not a workflow.
- **What we offer:**
  1. **You choose where the AI runs**: Azure in your region, or a local model with no data leaving the network.
  2. **Real controls, not just capture**: PO match, 3-way match, duplicate and near-duplicate detection, vendor bank and tax-ID verification, budget checks and policy rules, combined into a risk score.
  3. **AI that explains itself and can't overrule controls**: the AI investigates and writes a briefing, but the mandatory checks are fixed code, and a human approves.
  4. **A full audit trail**: original document plus hash, every AI output, every human correction, every decision, and an audit log of every write.
  5. **Open stack and low cost**: PostgreSQL, FastAPI, React; no per-seat licence.

**40. Their AI is trained on millions of invoices.**
We don't claim better raw extraction accuracy. (1) Extraction is **pluggable**: if Azure Document Intelligence reads your invoices better, call it and keep our controls and audit trail on top. (2) What matters is accuracy **on your vendors**, which `extraction_feedback` measures continuously. (3) Our value is in what happens *after* capture: matching, controls, risk and explanation. All money arithmetic is done by code.

**41. Support and the bus factor.**
As a capstone there is no 24/7 support. A production offer would be a managed service with an SLA, monitoring (AI usage and failures are already recorded in `agent_runs` / `agent_steps`), runbooks and documentation. The stack is standard, so any Python or React developer can take it over.

**42. 3-year total cost of ownership.**
Build it from the client's numbers: hosting (a small VM + managed PostgreSQL), AI usage (gpt-4.1 at a few thousand tokens per invoice: cents per invoice; nothing extra with a local model), plus part-time maintenance. Compare with per-invoice SaaS pricing or enterprise licences plus implementation fees, and show the break-even volume. Don't make up numbers in front of a client.

**43. ERP integration.** [Admit + fix]
Not built. The admin portal schedules payments for approved invoices and marks them paid, but that is internal. Approved invoices are fully structured (header, lines, tax lines, PO, cost center), so posting them is an export job: Tally XML, SAP OData/IDoc, Zoho Books API. A CSV export of approved invoices is the quick first step.

**44. Compliance.**
Not certified, and we don't claim it. What exists: Argon2 passwords, role-based access on every endpoint, immediate lock-out of deactivated users, parameterised SQL, redaction before AI calls, a SHA-256 on every original, a separate trail for AI output, corrections and approvals, and an `audit_log` of every write. Before auditors would rely on it, fix answers 9 and 10 (no hard deletes, enforced append-only). Path: SOC 2 / ISO 27001 for the hosting operation and a DPDP-compliant DPA.

**45. Measurable results.**
The system already measures most of it (`/analytics/*` and the admin dashboard): **cycle time** from upload to decision, **exceptions** and **risk distribution**, **duplicates caught**, **AI extraction accuracy** per field, **aging** of unpaid invoices, and **budget vs actual** per cost center. Agree the KPIs and baseline before a 3-month pilot on one business unit.

**46. Liability for a wrong amount.**
**A human approves every payment.** The AI suggests, the clerk verifies, the approver decides with a note (a longer justification for escalated invoices), and an admin schedules the payment. Every step is logged. The system makes errors less likely (recomputed arithmetic, PO and 3-way match, duplicate checks) and traceable when they happen. Liability follows your delegation of authority, as it does with manual entry today.

**47. Adoption.**
(1) It must be faster than their current way. Bulk upload with automatic vendor matching and PO linking is the main answer. (2) Support their inputs: photos, scans, Word and Excel files are already accepted; email-in is the next most requested feature. (3) Show clerks the benefit: fewer approval chases, and an assistant that answers "where is invoice X?" or "what did we spend with Acme?". Start with a pilot team.

**48. Scaling vendors.** [Fixed]
There is now a vendor API and screen: clerks create and edit vendors, and an **approver must verify** a vendor (bank, tax ID) before it counts as verified, because bank-detail changes are a classic fraud route. In bulk upload, a **vendor-matching agent** finds the vendor from the document (tax ID, email domain, PO number, name). Uncertain matches go to the clerk, and an unknown vendor can be created from the batch screen. The schema handles 8,000 vendors easily. Still to add: bulk import from the ERP and GSTIN format validation.

**49. Exit and data portability.**
Everything is in standard PostgreSQL, including the documents, so a `pg_dump` is a complete export. There is no proprietary format and no lock-in. A friendlier export (CSV per table plus a ZIP of original files) is easy to add and can be committed to in the contract.

**50. One sentence.**
*"An invoice approval system you control, where AI reads and investigates every invoice but can never overrule the fixed financial controls, and every document, AI output, correction and decision is recorded so an auditor can trace exactly who decided what, for far less than an enterprise AP suite."*

## Part E: New features — procurement, agents and bulk upload

**51. Who approves a PO?** [Admit + fix]
Nobody. A clerk's PO is `open` and usable at once. The approver signs off only at invoice time, after the goods were ordered and received. The fix: a `pending_approval` status for new POs, approve/reject endpoints for the approver role (not the PO's creator), no GRNs or invoice links until approved, and optional auto-approval under an admin-set amount.

**52. One clerk makes all three documents.** [Admit + fix]
Correct, and it's the most important remaining control gap. One clerk can create the vendor, the PO and the GRN and upload the invoice. The checks still help: the vendor must be **verified by an approver**, bank and tax ID on the invoice are compared with the vendor master, and the approver sees everything. But the three documents are not independent. The fix: a separate **receiver** role for GRNs, a PO approval step (answer 51), and a rule that the approver cannot be anyone who touched the vendor, PO, GRN or invoice.

**53. Free-text "received by".** [Admit + fix]
True. The GRN row does record the signed-in clerk's role and id (`created_by_role`, `created_by_id`) and the audit log records the action, but `received_by` itself is free text. The fix: fill it from the signed-in user, or link it to a receiver account.

**54. Is the GRN created automatically from the invoice?** [Defend]
No, on purpose. A GRN is only created when a clerk clicks **Record goods receipt** on the PO page (`POST /grns/`). Invoice upload and submit only *read* GRNs. If the invoice created the receipt, it would always match itself and the 3-way match would prove nothing. If an invoice is submitted before goods are received, the 3-way match fails ("No goods have been received against PO …"), the risk score rises, and the approver sees it. Server-side GRN rules: PO must be open or partially received, received date not before the order date, lines must belong to the PO, rejected ≤ received, no over-receipt across GRNs, and the PO row is locked while saving. A GRN can't be edited; a correction is a new GRN.

**55. Wrong PO linked automatically.** [Defend]
Linking is conservative (`app/services/procurement.py`):
1. A printed PO number links only to a PO of the **same vendor** that isn't cancelled.
2. With no printed number, the system looks for the vendor's PO with the **same items**: first the same item names and quantities (price breaks a tie), then a PO that contains all the invoice's items. It links **only when exactly one PO matches**. If two could match, it links nothing and the clerk picks.
3. Closed and cancelled POs are never matched.
4. Even after linking, the PO match and 3-way match still check prices and quantities, so a wrong link shows up as failed checks.

**56. Why LangGraph, and can the LLM skip controls?** [Defend]
The review is a graph (`agent/graph/review_graph.py`):
`verification → compliance → risk assessment → orchestrator ⇄ tools → route by risk → standard / detailed / escalated review → save`.
The first three nodes are a **fixed sequence on purpose**: they are the mandatory controls, written as code, so the LLM can't skip them or change their results. After that, the orchestrator LLM chooses extra investigations in a loop (with a tool-call limit) and writes the approver's briefing. **It may escalate an invoice but can never lower its risk.** LangGraph gives us the loop, the branching and a recorded trace of each step, which the approver and auditor can open.

**57. What does the AI decide?** [Defend]
Nothing final. It **reads** the document (extraction), **suggests** a vendor match (accepted automatically only at ≥ 60% confidence and only from vendors a lookup returned), **investigates** and **writes a briefing**, can **escalate**, and **answers questions** read-only. It cannot approve, reject, pay, edit master data or lower a risk score. Approval is a human approver; payment is an admin.

**58. Vendor agent picks the wrong vendor.** [Defend]
The vendor agent (`agent/vendor_match/`) is restricted: at most 4 tool calls, it can only choose a vendor that one of its lookups returned, it never sees bank numbers, and a match on name alone is capped at 80% confidence. Below 60% the file goes to the clerk as "needs vendor". After that, the invoice still has to pass **vendor verification** (bank account, tax ID and email domain on the document against the vendor master) and a human approval, so a wrong vendor shows up as failed checks long before payment.

**59. The risk score.** [Defend]
Each failed check adds a fixed number of points for its type, and a warning adds a fraction of that, capped at 100 (`agent/tools/risk.py`, points in `agent/tools/rules.py`). **Only deterministic checks count; AI advisory checks never move the score.** Three critical flags force high risk whatever the score: bank account mismatch, suspended vendor, exact duplicate. **Low 0–24 → standard review, medium 25–59 → detailed review, high 60–100 → escalated review**, which needs a written justification. The thresholds (`risk_medium_at`, `risk_high_at`) are **admin settings**, so the finance team sets its own risk appetite. The approver sees the score *and* the list of factors behind it, so it is never a black box.

**60. Is the assistant RAG? Is it safe?** [Defend]
It's a **tool-calling agent**, and RAG is one of its six tools. Five tools are fixed, read-only, parameterised SQL queries (invoices, one invoice, spend summary, vendor overview, my pending work); the sixth searches the policy documents (RAG). Safety:
- The LLM never writes SQL; it can only call the six queries.
- Results are **scoped to the user**: a clerk only sees their own invoices.
- Requests like "approve" or "pay" are caught **before** the LLM is called and get a read-only reply.
- Answers come only from tool results, and the UI shows which lookups were used.
- At most 4 tool calls per question, and results are truncated.

**61. `REAL[]` instead of pgvector.** [Defend for this size]
The policy set is small (three policies, one chunk per numbered clause). Vectors are loaded into memory once and searched with numpy, which is instant at this size, and it avoids a database extension that managed PostgreSQL may not offer. Search is hybrid (80% cosine similarity + 20% keyword) because a small local embedding model (`bge-small`, no API cost) can miss exact terms like "GSTIN". If the corpus grew to thousands of documents, moving to pgvector is a contained change in `agent/rag/store.py`.

**62. Bulk upload crashes and duplicates.** [Defend]
Files are stored first as `queued` rows (fast), then processed by workers. **Rows left in `processing` by a crash are re-queued by a sweep that runs every minute**, and a row that keeps failing is marked `failed` after a set number of attempts. Each file becomes an invoice only when the clerk confirms it. Duplicates are caught at three points: the same file in the batch, the same file already uploaded as an invoice (SHA-256), and the same vendor + invoice number at extraction.

**63. AI provider down during the demo.** [Defend + prepare]
The process doesn't depend on the AI. Extraction failure → manual entry; review agent failure → the mandatory controls still run and a rule-based briefing is used; 429 → back-off and retry. Before the demo: check the Foundry key and quota, keep bulk uploads small (the deployment is capped at 30k tokens per minute), and have the backend restarted and warmed up. `AI_PROVIDER=local` with Ollama is a fallback that needs no internet.

**64. What is tested?**
**488 backend tests**: unit tests for every control and tool, the review graph, the vendor agent, RAG, the assistant's guardrails, document reading and conversion, PDF storage, procurement (including PO auto-linking), security, migrations and schemas, plus **end-to-end tests** of the invoice lifecycle and bulk upload (`backend/e2e_tests/`). The AI is replaced by fakes in unit tests, so they run without a model or network. The gap is the frontend (answer 32).

---

### Fix before the presentation (cheap, removes easy attacks)
1. **Rename `DESIGN.md` and remove the BMW references** (Q31). Ten minutes.
2. **Run the labelled bulk set and note the real extraction accuracy** (Q28), so you can quote a number.
3. **Decide the GRN story for the demo** (Q54): record a GRN before submitting so the 3-way match passes, or skip it to show the "goods not received" control.
4. **Restart the backend and check the Foundry quota** (Q63).

### Biggest open gaps (admit them, give the fix)
1. **Separation of duties**: one clerk can make the vendor, PO, GRN and invoice (Q4, Q52). Fix: receiver role, PO approval, "approver touched nothing" rule.
2. **No PO approval** (Q51).
3. **Append-only and no-delete not enforced in the database** (Q9, Q10). Fix: restricted database role plus triggers.
4. **No connection pool** (Q2) and **token in localStorage** (Q21).
5. **No ERP posting or export** (Q35, Q43).
