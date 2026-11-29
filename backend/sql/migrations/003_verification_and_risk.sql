-- 003: Deterministic verification checks and risk scoring (Phase 2).
--
--   invoice_checks  more check types, the evidence behind each result,
--                   and whether a check came from rules or the AI
--   invoices        risk score / level and the review tier it implies
--   risk_assessments one row per scoring run with the contributing factors

-- ---------------------------------------------------------------
-- invoice_checks
-- ---------------------------------------------------------------
ALTER TABLE invoice_checks DROP CONSTRAINT IF EXISTS ck_checks_type;
ALTER TABLE invoice_checks
    ADD CONSTRAINT ck_checks_type CHECK (check_type IN (
        -- original checks
        'duplicate', 'line_total', 'invoice_total', 'missing_field', 'text_readable',
        -- Phase 2 checks
        'vendor_verification', 'po_match', 'three_way_match',
        'semantic_duplicate', 'anomaly', 'authenticity',
        -- Phase 3 (policy RAG)
        'policy'
    ));

ALTER TABLE invoice_checks
    -- Structured facts behind the result (matched lines, amounts, ids...)
    ADD COLUMN IF NOT EXISTS evidence JSONB,
    -- rule = deterministic control, ai = advisory model output
    ADD COLUMN IF NOT EXISTS source VARCHAR(10) NOT NULL DEFAULT 'rule';

ALTER TABLE invoice_checks
    ADD CONSTRAINT ck_checks_source CHECK (source IN ('rule', 'ai'));

-- Existing AI advisory rows were marked in their text only
UPDATE invoice_checks SET source = 'ai' WHERE details LIKE '[AI advisory]%';

-- ---------------------------------------------------------------
-- Risk on the invoice (latest assessment, for queues and filters)
-- ---------------------------------------------------------------
ALTER TABLE invoices
    ADD COLUMN IF NOT EXISTS risk_score  SMALLINT,
    ADD COLUMN IF NOT EXISTS risk_level  VARCHAR(10),
    ADD COLUMN IF NOT EXISTS review_tier VARCHAR(20);

ALTER TABLE invoices
    ADD CONSTRAINT ck_invoices_risk_score  CHECK (risk_score IS NULL OR risk_score BETWEEN 0 AND 100),
    ADD CONSTRAINT ck_invoices_risk_level  CHECK (risk_level IS NULL OR risk_level IN ('low', 'medium', 'high')),
    ADD CONSTRAINT ck_invoices_review_tier CHECK (review_tier IS NULL OR review_tier IN ('standard', 'detailed', 'escalated'));

CREATE INDEX IF NOT EXISTS ix_invoices_risk_level ON invoices (risk_level);

-- ---------------------------------------------------------------
-- Risk assessment history
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS risk_assessments (
    assessment_id BIGSERIAL PRIMARY KEY,
    invoice_id    INTEGER     NOT NULL REFERENCES invoices (invoice_id) ON DELETE CASCADE,
    score         SMALLINT    NOT NULL,
    level         VARCHAR(10) NOT NULL,
    review_tier   VARCHAR(20) NOT NULL,
    -- [{check_type, result, points, reason}, ...]
    factors       JSONB       NOT NULL DEFAULT '[]'::jsonb,
    summary       TEXT,
    rules_version VARCHAR(20) NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_risk_score CHECK (score BETWEEN 0 AND 100),
    CONSTRAINT ck_risk_level CHECK (level IN ('low', 'medium', 'high')),
    CONSTRAINT ck_risk_tier  CHECK (review_tier IN ('standard', 'detailed', 'escalated'))
);

CREATE INDEX IF NOT EXISTS ix_risk_assessments_invoice ON risk_assessments (invoice_id, created_at DESC);
