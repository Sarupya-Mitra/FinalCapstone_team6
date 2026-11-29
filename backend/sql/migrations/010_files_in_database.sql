-- 010: Keep the original uploaded file in the database (no more backend/uploads).
--
--   invoice_original_files.file_data   the untouched upload (PDF, image, DOCX, TXT ...)
--   invoice_original_files.mime_type   its media type, so it can be served back as-is
--   original_file_location             legacy disk path; NULL for every new upload.
--                                      Existing rows are moved into file_data by
--                                      `python migrate_uploads_to_db.py`.
--   invoices.source_type               + 'document' (DOCX/ODT/RTF/XLSX) and 'text'
--                                      (TXT/CSV/HTML), converted to PDF on upload.

ALTER TABLE invoice_original_files
    ADD COLUMN IF NOT EXISTS file_data BYTEA,
    ADD COLUMN IF NOT EXISTS mime_type VARCHAR(100);

ALTER TABLE invoice_original_files
    ALTER COLUMN original_file_location DROP NOT NULL;

ALTER TABLE invoice_original_files DROP CONSTRAINT IF EXISTS ck_original_file_has_data;
ALTER TABLE invoice_original_files
    ADD CONSTRAINT ck_original_file_has_data
    CHECK (file_data IS NOT NULL OR original_file_location IS NOT NULL);

ALTER TABLE invoices DROP CONSTRAINT IF EXISTS ck_invoices_source_type;
ALTER TABLE invoices
    ADD CONSTRAINT ck_invoices_source_type
    CHECK (source_type IN ('pdf', 'image', 'document', 'text'));
