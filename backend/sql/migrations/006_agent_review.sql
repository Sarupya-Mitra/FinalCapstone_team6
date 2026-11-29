-- 006: Agentic review (Phase 4).
--
--   risk_assessments  + the orchestrator's briefing for the approver, the
--                       investigations it ran and the review route taken
--   escalations         invoices routed to escalated review, by the rules
--                       (high risk) or by the agent (with its reason), and
--                       how an approver resolved them

ALTER TABLE risk_assessments
    ADD COLUMN IF NOT EXISTS briefing        TEXT,
    -- ai = written by the orchestrator LLM, rule = deterministic fallback
    ADD COLUMN IF NOT EXISTS briefing_source VARCHAR(10),
    -- [{tool, args, summary}, ...] read-only lookups the agent chose to run
    ADD COLUMN IF NOT EXISTS investigations  JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS agent_run_id    BIGINT;

ALTER TABLE risk_assessments
    ADD CONSTRAINT ck_risk_briefing_source
        CHECK (briefing_source IS NULL OR briefing_source IN ('ai', 'rule'));

CREATE TABLE IF NOT EXISTS escalations (
    escalation_id         BIGSERIAL PRIMARY KEY,
    invoice_id            INTEGER     NOT NULL REFERENCES invoices (invoice_id) ON DELETE CASCADE,
    raised_by             VARCHAR(10) NOT NULL,           -- rules | agent
    reason                TEXT        NOT NULL,
    status                VARCHAR(10) NOT NULL DEFAULT 'open',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_by_approver  INTEGER     REFERENCES approvers (app_id) ON DELETE RESTRICT,
    resolved_at           TIMESTAMPTZ,
    resolution            VARCHAR(10),                    -- approved | rejected
    resolution_note       TEXT,
    CONSTRAINT ck_escalations_raised_by CHECK (raised_by IN ('rules', 'agent')),
    CONSTRAINT ck_escalations_status CHECK (status IN ('open', 'resolved')),
    CONSTRAINT ck_escalations_resolution CHECK (
        (status = 'open' AND resolved_at IS NULL)
        OR (status = 'resolved' AND resolved_at IS NOT NULL AND resolution IN ('approved', 'rejected'))
    )
);

-- At most one open escalation per invoice
CREATE UNIQUE INDEX IF NOT EXISTS uq_escalations_open
    ON escalations (invoice_id) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS ix_escalations_status ON escalations (status, created_at);
