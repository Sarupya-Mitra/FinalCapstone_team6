-- 005: Procurement policies for RAG-based policy validation (Phase 3).
--
--   policy_documents  the organisation's policy texts (versioned, retirable)
--   policy_chunks     clause-sized pieces of a document with an embedding
--                     stored as REAL[] (cosine similarity is computed in
--                     Python; no pgvector extension needed)
--   policy_rules      the machine-checkable parts of the policies, evaluated
--                     deterministically and citing the clause they enforce

CREATE TABLE IF NOT EXISTS policy_documents (
    document_id      SERIAL PRIMARY KEY,
    code             VARCHAR(20)  NOT NULL UNIQUE,      -- e.g. AP-POL
    title            VARCHAR(200) NOT NULL,
    version          VARCHAR(20)  NOT NULL DEFAULT '1.0',
    category         VARCHAR(50)  NOT NULL DEFAULT 'procurement',
    effective_date   DATE,
    status           VARCHAR(10)  NOT NULL DEFAULT 'active',
    source_filename  VARCHAR(255),
    content          TEXT         NOT NULL,
    content_sha256   VARCHAR(64)  NOT NULL,
    uploaded_by_role VARCHAR(20),
    uploaded_by_id   INTEGER,
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_policy_documents_status CHECK (status IN ('active', 'retired')),
    CONSTRAINT ck_policy_documents_content CHECK (length(trim(content)) > 0)
);

CREATE TABLE IF NOT EXISTS policy_chunks (
    chunk_id        BIGSERIAL PRIMARY KEY,
    document_id     INTEGER      NOT NULL REFERENCES policy_documents (document_id) ON DELETE CASCADE,
    chunk_index     INTEGER      NOT NULL,
    clause_ref      VARCHAR(30),                         -- e.g. 4.2
    heading         VARCHAR(300),
    content         TEXT         NOT NULL,
    embedding       REAL[]       NOT NULL,
    embedding_model VARCHAR(100) NOT NULL,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT uq_policy_chunks_index UNIQUE (document_id, chunk_index),
    CONSTRAINT ck_policy_chunks_embedding CHECK (cardinality(embedding) > 0)
);

CREATE INDEX IF NOT EXISTS ix_policy_chunks_document ON policy_chunks (document_id);
CREATE INDEX IF NOT EXISTS ix_policy_chunks_model ON policy_chunks (embedding_model);

CREATE TABLE IF NOT EXISTS policy_rules (
    rule_id     SERIAL PRIMARY KEY,
    rule_key    VARCHAR(50)  NOT NULL UNIQUE,
    description TEXT         NOT NULL,
    params      JSONB        NOT NULL DEFAULT '{}'::jsonb,
    severity    VARCHAR(10)  NOT NULL DEFAULT 'fail',
    active      BOOLEAN      NOT NULL DEFAULT TRUE,
    -- the clause this rule enforces (shown as the citation)
    document_id INTEGER      REFERENCES policy_documents (document_id) ON DELETE SET NULL,
    clause_ref  VARCHAR(30),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_policy_rules_severity CHECK (severity IN ('fail', 'warning')),
    -- only rules the application knows how to evaluate
    CONSTRAINT ck_policy_rules_key CHECK (rule_key IN (
        'po_required_above',
        'unverified_vendor_limit',
        'max_invoice_age_days',
        'allowed_currencies',
        'payment_terms_match',
        'tax_required_above'
    ))
);
