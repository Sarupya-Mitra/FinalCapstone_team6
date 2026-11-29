-- 011: Bulk invoice upload with automatic vendor matching.
--
--   upload_batches        one bulk upload by a clerk
--   upload_batch_items    one file of a batch. It is a STAGING row: the file is
--                         read, extracted and matched to a vendor here, and only
--                         becomes an invoice when the clerk confirms it (so
--                         invoices.vendor_id stays NOT NULL).
--
-- Item lifecycle (status):
--   queued -> processing -> ready         vendor found, can be confirmed
--                        -> needs_vendor  no vendor: pick one or create one
--                        -> duplicate     the same file is already an invoice
--                        -> failed        unreadable / unsupported (retryable)
--   ready  -> confirmed (invoice_id set)  |  any -> discarded
-- While processing, `stage` says where it is: reading | extracting | matching.
-- The worker claims rows with FOR UPDATE SKIP LOCKED and refreshes locked_at;
-- rows stuck in processing (server restart) are put back in the queue.

CREATE TABLE IF NOT EXISTS upload_batches (
    batch_id     SERIAL       PRIMARY KEY,
    clerk_id     INTEGER      NOT NULL REFERENCES clerks (c_id) ON DELETE RESTRICT,
    name         VARCHAR(200),
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_upload_batches_clerk ON upload_batches (clerk_id, batch_id DESC);

CREATE TABLE IF NOT EXISTS upload_batch_items (
    item_id                 SERIAL        PRIMARY KEY,
    batch_id                INTEGER       NOT NULL REFERENCES upload_batches (batch_id) ON DELETE CASCADE,
    original_filename       VARCHAR(255)  NOT NULL,
    file_size_bytes         BIGINT        NOT NULL,
    sha256                  CHAR(64)      NOT NULL,
    file_data               BYTEA,                       -- the upload; cleared once confirmed/discarded
    mime_type               VARCHAR(100),
    source_type             VARCHAR(10),                 -- pdf | image | document | text

    status                  VARCHAR(20)   NOT NULL DEFAULT 'queued',
    stage                   VARCHAR(20),
    attempts                INTEGER       NOT NULL DEFAULT 0,
    locked_at               TIMESTAMPTZ,
    error_message           TEXT,

    -- converted + compressed PDF (preview; becomes invoice_files on confirm)
    pdf_data                BYTEA,
    pdf_page_count          INTEGER,
    pdf_original_size       BIGINT,

    -- text read from the document (becomes invoice_document_text on confirm)
    document_text           TEXT,
    text_source             VARCHAR(12),
    text_confidence         NUMERIC(5, 2),
    text_details            JSONB,

    -- AI extraction (becomes invoice fields + extraction_runs on confirm)
    extracted_json          JSONB,
    extraction_status       VARCHAR(20),
    extraction_error        TEXT,
    extraction_provider     VARCHAR(40),
    extraction_model        VARCHAR(200),
    extraction_ms           INTEGER,

    -- vendor resolution
    vendor_facts            JSONB,                       -- what the document says about its issuer
    matched_vendor_id       INTEGER       REFERENCES vendors (vendor_id) ON DELETE SET NULL,
    match_method            VARCHAR(20),                 -- deterministic | agent | fuzzy | manual | created
    match_confidence        NUMERIC(4, 3),
    match_evidence          JSONB,                       -- reasons for the chosen vendor
    vendor_candidates       JSONB,                       -- other existing vendors it might belong to
    new_vendor_draft        JSONB,                       -- prefilled vendor form when nothing matched
    draft_group_key         VARCHAR(200),                -- same unknown vendor across files
    agent_trace             JSONB,                       -- tools the vendor agent chose
    duplicate_of_invoice_id INTEGER       REFERENCES invoices (invoice_id) ON DELETE SET NULL,

    invoice_id              INTEGER       REFERENCES invoices (invoice_id) ON DELETE SET NULL,
    created_at              TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ   NOT NULL DEFAULT now(),
    processed_at            TIMESTAMPTZ,

    CONSTRAINT ck_batch_items_status CHECK (status IN (
        'queued', 'processing', 'ready', 'needs_vendor', 'duplicate', 'failed', 'confirmed', 'discarded')),
    CONSTRAINT ck_batch_items_stage CHECK (stage IS NULL OR stage IN ('reading', 'extracting', 'matching')),
    CONSTRAINT ck_batch_items_size CHECK (file_size_bytes > 0),
    CONSTRAINT ck_batch_items_confidence CHECK (match_confidence IS NULL OR match_confidence BETWEEN 0 AND 1),
    CONSTRAINT uq_batch_items_file UNIQUE (batch_id, sha256)
);

CREATE INDEX IF NOT EXISTS ix_batch_items_batch ON upload_batch_items (batch_id, item_id);
CREATE INDEX IF NOT EXISTS ix_batch_items_queue ON upload_batch_items (item_id) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS ix_batch_items_processing ON upload_batch_items (locked_at) WHERE status = 'processing';

-- Vendors created from a bulk-upload suggestion are recorded as such
ALTER TABLE vendors ADD COLUMN IF NOT EXISTS created_from VARCHAR(20) NOT NULL DEFAULT 'manual';
ALTER TABLE vendors DROP CONSTRAINT IF EXISTS ck_vendors_created_from;
ALTER TABLE vendors ADD CONSTRAINT ck_vendors_created_from CHECK (created_from IN ('manual', 'bulk_suggestion'));
