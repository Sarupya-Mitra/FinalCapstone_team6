-- 001: Observability for every AI interaction.
--
-- agent_runs  : one row per logical AI task (an extraction, a review,
--               later a full agent-graph run or an assistant chat turn).
-- agent_steps : one row per LLM call or tool call inside a run (or
--               standalone when no run is active).
--
-- Prompts and invoice contents are NOT stored here; only metrics,
-- status and small metadata, so this table is safe to show on dashboards.

CREATE TABLE IF NOT EXISTS agent_runs (
    run_id            BIGSERIAL PRIMARY KEY,
    invoice_id        INTEGER REFERENCES invoices (invoice_id) ON DELETE SET NULL,
    run_type          VARCHAR(40)  NOT NULL,          -- extraction, review, verification, assistant, ...
    provider          VARCHAR(50),
    model_name        VARCHAR(100),
    status            VARCHAR(20)  NOT NULL DEFAULT 'running',
    started_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    finished_at       TIMESTAMPTZ,
    duration_ms       INTEGER,
    llm_calls         INTEGER      NOT NULL DEFAULT 0,
    tool_calls        INTEGER      NOT NULL DEFAULT 0,
    prompt_tokens     INTEGER      NOT NULL DEFAULT 0,
    completion_tokens INTEGER      NOT NULL DEFAULT 0,
    cost_usd          NUMERIC(12, 6) NOT NULL DEFAULT 0,
    error_message     TEXT,
    CONSTRAINT ck_agent_runs_status
        CHECK (status IN ('running', 'success', 'failed'))
);

CREATE INDEX IF NOT EXISTS ix_agent_runs_invoice ON agent_runs (invoice_id);
CREATE INDEX IF NOT EXISTS ix_agent_runs_started ON agent_runs (started_at);
CREATE INDEX IF NOT EXISTS ix_agent_runs_type    ON agent_runs (run_type);

CREATE TABLE IF NOT EXISTS agent_steps (
    step_id           BIGSERIAL PRIMARY KEY,
    run_id            BIGINT REFERENCES agent_runs (run_id) ON DELETE CASCADE,
    step_type         VARCHAR(10)  NOT NULL,          -- llm | tool
    name              VARCHAR(100) NOT NULL,          -- chat_completion, verify_vendor, ...
    provider          VARCHAR(50),
    model_name        VARCHAR(100),
    status            VARCHAR(20)  NOT NULL,
    latency_ms        INTEGER,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    cost_usd          NUMERIC(12, 6),
    error_message     TEXT,
    metadata          JSONB,
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_agent_steps_type
        CHECK (step_type IN ('llm', 'tool')),
    CONSTRAINT ck_agent_steps_status
        CHECK (status IN ('success', 'failed', 'timeout', 'rate_limited'))
);

CREATE INDEX IF NOT EXISTS ix_agent_steps_run     ON agent_steps (run_id);
CREATE INDEX IF NOT EXISTS ix_agent_steps_created ON agent_steps (created_at);
