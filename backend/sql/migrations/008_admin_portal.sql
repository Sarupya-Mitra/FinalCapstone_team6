-- 008: Admin portal (Phase 6).
--
--   admins               the fourth role: runs the portal, users, settings, payments
--   departments          organisational units
--   cost_centers         budget holders inside a department
--   budgets              annual budget per cost center (budget vs actual)
--   invoices / POs       + cost_center_id (whose budget the spend hits)
--   payments             approved invoices scheduled and paid (AP-POL 5)
--   system_settings      editable thresholds (risk levels, PO tolerances ...)
--   audit_log            who did what, when, on which record (every write API)
--   extraction_feedback  AI-extracted value vs the value the clerk submitted,
--                        per field (human feedback for extraction accuracy)
--   assistant_messages   the conversational assistant's history

-- ---------------------------------------------------------------
-- Admins
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS admins (
    adm_id       SERIAL PRIMARY KEY,
    adm_name     VARCHAR(100) NOT NULL,
    adm_email    VARCHAR(255) NOT NULL UNIQUE,
    adm_password VARCHAR(255) NOT NULL,            -- argon2 hash
    is_active    BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Every user of every role in one shape (user management, audit names)
CREATE OR REPLACE VIEW app_users AS
    SELECT 'clerk'::varchar(20) AS role, c_id AS id, c_name AS name, c_email AS email, is_active, created_at FROM clerks
    UNION ALL
    SELECT 'approver', app_id, app_name, app_email, is_active, created_at FROM approvers
    UNION ALL
    SELECT 'auditor', aud_id, aud_name, aud_email, is_active, created_at FROM auditors
    UNION ALL
    SELECT 'admin', adm_id, adm_name, adm_email, is_active, created_at FROM admins;

-- ---------------------------------------------------------------
-- Organisation and budgets
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS departments (
    department_id SERIAL PRIMARY KEY,
    code          VARCHAR(20)  NOT NULL UNIQUE,
    name          VARCHAR(100) NOT NULL,
    head_name     VARCHAR(100),
    active        BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS cost_centers (
    cost_center_id SERIAL PRIMARY KEY,
    code           VARCHAR(20)  NOT NULL UNIQUE,
    name           VARCHAR(100) NOT NULL,
    department_id  INTEGER      NOT NULL REFERENCES departments (department_id) ON DELETE RESTRICT,
    active         BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS budgets (
    budget_id      SERIAL PRIMARY KEY,
    cost_center_id INTEGER        NOT NULL REFERENCES cost_centers (cost_center_id) ON DELETE CASCADE,
    fiscal_year    INTEGER        NOT NULL,          -- e.g. 2026 = Apr 2026 .. Mar 2027
    currency       CHAR(3)        NOT NULL DEFAULT 'INR',
    amount         NUMERIC(14, 2) NOT NULL,
    updated_at     TIMESTAMPTZ    NOT NULL DEFAULT now(),
    CONSTRAINT uq_budgets UNIQUE (cost_center_id, fiscal_year, currency),
    CONSTRAINT ck_budgets_amount CHECK (amount >= 0),
    CONSTRAINT ck_budgets_year CHECK (fiscal_year BETWEEN 2000 AND 2100)
);

ALTER TABLE invoices
    ADD COLUMN IF NOT EXISTS cost_center_id INTEGER REFERENCES cost_centers (cost_center_id) ON DELETE SET NULL;
ALTER TABLE purchase_orders
    ADD COLUMN IF NOT EXISTS cost_center_id INTEGER REFERENCES cost_centers (cost_center_id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_invoices_cost_center ON invoices (cost_center_id);

-- ---------------------------------------------------------------
-- Payments
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS payments (
    payment_id         SERIAL PRIMARY KEY,
    invoice_id         INTEGER        NOT NULL UNIQUE REFERENCES invoices (invoice_id) ON DELETE RESTRICT,
    status             VARCHAR(12)    NOT NULL DEFAULT 'scheduled',
    amount             NUMERIC(14, 2) NOT NULL,
    currency           CHAR(3)        NOT NULL,
    scheduled_date     DATE           NOT NULL,
    paid_date          DATE,
    method             VARCHAR(20)    NOT NULL DEFAULT 'bank_transfer',
    reference          VARCHAR(100),
    -- snapshot of the registered account paid into (AP-POL 5.2)
    bank_account_last4 VARCHAR(4),
    created_by_admin   INTEGER        REFERENCES admins (adm_id) ON DELETE RESTRICT,
    created_at         TIMESTAMPTZ    NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ    NOT NULL DEFAULT now(),
    CONSTRAINT ck_payments_status CHECK (status IN ('scheduled', 'paid', 'cancelled')),
    CONSTRAINT ck_payments_method CHECK (method IN ('bank_transfer', 'cheque', 'upi')),
    CONSTRAINT ck_payments_amount CHECK (amount > 0),
    CONSTRAINT ck_payments_paid CHECK ((status = 'paid') = (paid_date IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS ix_payments_status ON payments (status, scheduled_date);

-- ---------------------------------------------------------------
-- Editable settings
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS system_settings (
    key         VARCHAR(60)  PRIMARY KEY,
    value       JSONB        NOT NULL,
    description TEXT         NOT NULL,
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_by  VARCHAR(120)
);

-- ---------------------------------------------------------------
-- Audit log (append-only by convention: the API never updates or deletes it)
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id    BIGSERIAL    PRIMARY KEY,
    occurred_at TIMESTAMPTZ  NOT NULL DEFAULT now(),
    actor_role  VARCHAR(20)  NOT NULL,
    actor_id    INTEGER,
    actor_name  VARCHAR(120),
    action      VARCHAR(60)  NOT NULL,      -- e.g. invoice.submit, payment.paid
    entity_type VARCHAR(40)  NOT NULL,      -- invoice, vendor, payment, user ...
    entity_id   VARCHAR(60),
    details     JSONB        NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS ix_audit_occurred ON audit_log (occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_audit_entity ON audit_log (entity_type, entity_id);
CREATE INDEX IF NOT EXISTS ix_audit_actor ON audit_log (actor_role, actor_id);

-- ---------------------------------------------------------------
-- Human feedback on AI extraction
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS extraction_feedback (
    feedback_id BIGSERIAL    PRIMARY KEY,
    invoice_id  INTEGER      NOT NULL REFERENCES invoices (invoice_id) ON DELETE CASCADE,
    run_id      INTEGER      REFERENCES extraction_runs (run_id) ON DELETE SET NULL,
    field_name  VARCHAR(40)  NOT NULL,
    ai_value    TEXT,
    final_value TEXT,
    matched     BOOLEAN      NOT NULL,
    text_source VARCHAR(12),
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT uq_feedback UNIQUE (invoice_id, field_name)
);

CREATE INDEX IF NOT EXISTS ix_feedback_field ON extraction_feedback (field_name, matched);

-- ---------------------------------------------------------------
-- Assistant conversations
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS assistant_messages (
    message_id      BIGSERIAL   PRIMARY KEY,
    conversation_id UUID        NOT NULL,
    user_role       VARCHAR(20) NOT NULL,
    user_id         INTEGER     NOT NULL,
    sender          VARCHAR(10) NOT NULL,
    content         TEXT        NOT NULL,
    tool_calls      JSONB       NOT NULL DEFAULT '[]'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_assistant_sender CHECK (sender IN ('user', 'assistant'))
);

CREATE INDEX IF NOT EXISTS ix_assistant_conversation ON assistant_messages (conversation_id, message_id);
CREATE INDEX IF NOT EXISTS ix_assistant_user ON assistant_messages (user_role, user_id, created_at DESC);
