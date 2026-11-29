-- 007: Reading scanned invoices and images (Phase 5).
--
--   invoices.source_type       how the invoice arrived: pdf | image (photo / scan
--                              converted to PDF on upload)
--   invoice_document_text      the text the system read from the document and
--                              HOW it was read (PDF text layer, Tesseract OCR,
--                              or a vision model), with OCR confidence. The
--                              verification controls use it for scans, which
--                              have no text layer.
--   extraction_runs.text_source / text_confidence   per extraction attempt

ALTER TABLE invoices
    ADD COLUMN IF NOT EXISTS source_type VARCHAR(10) NOT NULL DEFAULT 'pdf';

ALTER TABLE invoices
    ADD CONSTRAINT ck_invoices_source_type CHECK (source_type IN ('pdf', 'image'));

CREATE TABLE IF NOT EXISTS invoice_document_text (
    invoice_id   INTEGER      PRIMARY KEY REFERENCES invoices (invoice_id) ON DELETE CASCADE,
    text_source  VARCHAR(12)  NOT NULL,
    confidence   NUMERIC(5, 2),               -- 0-100; NULL for a text layer
    page_count   INTEGER      NOT NULL,
    char_count   INTEGER      NOT NULL,
    content      TEXT         NOT NULL,
    details      JSONB        NOT NULL DEFAULT '{}'::jsonb,  -- per-page sources/confidence
    read_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_document_text_source CHECK (text_source IN ('text_layer', 'ocr', 'vision', 'mixed', 'none')),
    CONSTRAINT ck_document_text_confidence CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 100)
);

ALTER TABLE extraction_runs
    ADD COLUMN IF NOT EXISTS text_source     VARCHAR(12),
    ADD COLUMN IF NOT EXISTS text_confidence NUMERIC(5, 2);
