-- 012: Invoice adjustments (discounts, charges, tax breakdown) and the clerk's note.
--
--   invoice_adjustments  amounts between the subtotal and the total that are
--                        not line items:
--                          discount  subtracted (discount, rebate, advance paid,
--                                    negative round-off, TDS withheld ...)
--                          charge    added (delivery, freight, packing,
--                                    handling, insurance, positive round-off ...)
--                          tax       one tax line (CGST, SGST, IGST, VAT, cess ...).
--                                    Tax lines are the BREAKDOWN of
--                                    invoices.tax_amount, which stays the total tax.
--                        Net total = subtotal - discounts + charges + tax_amount.
--
--   invoices.clerk_note  optional note the clerk writes when submitting; shown
--                        to approvers and auditors.

CREATE TABLE IF NOT EXISTS invoice_adjustments (
    adjustment_id  SERIAL         PRIMARY KEY,
    invoice_id     INTEGER        NOT NULL REFERENCES invoices (invoice_id) ON DELETE CASCADE,
    line_no        INTEGER        NOT NULL CHECK (line_no >= 1),
    kind           VARCHAR(10)    NOT NULL CHECK (kind IN ('discount', 'charge', 'tax')),
    label          VARCHAR(100)   NOT NULL,
    amount         NUMERIC(14, 2) NOT NULL CHECK (amount >= 0),
    source         VARCHAR(10)    NOT NULL DEFAULT 'ai' CHECK (source IN ('ai', 'manual')),
    created_at     TIMESTAMPTZ    NOT NULL DEFAULT now(),
    CONSTRAINT uq_invoice_adjustments_line UNIQUE (invoice_id, line_no)
);
CREATE INDEX IF NOT EXISTS ix_invoice_adjustments_invoice ON invoice_adjustments (invoice_id);

ALTER TABLE invoices ADD COLUMN IF NOT EXISTS clerk_note TEXT;
ALTER TABLE invoices DROP CONSTRAINT IF EXISTS ck_invoices_clerk_note;
ALTER TABLE invoices ADD CONSTRAINT ck_invoices_clerk_note
    CHECK (clerk_note IS NULL OR char_length(clerk_note) <= 2000);
