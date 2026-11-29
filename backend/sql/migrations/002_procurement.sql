-- 002: Procurement master data for PO matching and three-way matching.
--
--   vendors (extended)    registered vendor master record used by verify_vendor()
--   purchase_orders       what was ordered, from whom, at what price
--   purchase_order_items
--   goods_received_notes  what was physically delivered against a PO
--   grn_items             received / rejected quantity per PO line
--   invoices (extended)   PO reference printed on the invoice + linked PO
--   po_item_receipts      view: ordered vs received vs accepted per PO line

-- ---------------------------------------------------------------
-- Vendor master data
-- ---------------------------------------------------------------
ALTER TABLE vendors
    ADD COLUMN IF NOT EXISTS registered_address  TEXT,
    ADD COLUMN IF NOT EXISTS email_domain        VARCHAR(255),
    ADD COLUMN IF NOT EXISTS phone               VARCHAR(30),
    -- Bank details: only the last 4 digits and a keyed hash are stored,
    -- never the full account number (see app/services/procurement.py).
    ADD COLUMN IF NOT EXISTS bank_account_last4  VARCHAR(4),
    ADD COLUMN IF NOT EXISTS bank_account_hash   VARCHAR(64),
    ADD COLUMN IF NOT EXISTS payment_terms_days  INTEGER NOT NULL DEFAULT 30,
    ADD COLUMN IF NOT EXISTS verification_status VARCHAR(20) NOT NULL DEFAULT 'unverified',
    ADD COLUMN IF NOT EXISTS verified_at         TIMESTAMPTZ;

ALTER TABLE vendors
    ADD CONSTRAINT ck_vendors_verification_status
        CHECK (verification_status IN ('unverified', 'verified', 'suspended')),
    ADD CONSTRAINT ck_vendors_payment_terms
        CHECK (payment_terms_days BETWEEN 0 AND 365),
    ADD CONSTRAINT ck_vendors_bank_last4
        CHECK (bank_account_last4 IS NULL OR bank_account_last4 ~ '^[0-9]{4}$');

-- ---------------------------------------------------------------
-- Purchase orders
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS purchase_orders (
    po_id                  SERIAL PRIMARY KEY,
    po_number              VARCHAR(50)  NOT NULL UNIQUE,
    vendor_id              INTEGER      NOT NULL REFERENCES vendors (vendor_id) ON DELETE RESTRICT,
    order_date             DATE         NOT NULL,
    expected_delivery_date DATE,
    currency               CHAR(3)      NOT NULL DEFAULT 'INR',
    subtotal               NUMERIC(14, 2) NOT NULL DEFAULT 0,
    tax_amount             NUMERIC(14, 2) NOT NULL DEFAULT 0,
    total_amount           NUMERIC(14, 2) NOT NULL DEFAULT 0,
    -- open -> partially_received -> received are derived from GRNs;
    -- closed / cancelled are set explicitly.
    status                 VARCHAR(20)  NOT NULL DEFAULT 'open',
    notes                  TEXT,
    created_by_role        VARCHAR(20),
    created_by_id          INTEGER,
    created_at             TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_po_status CHECK (status IN ('open', 'partially_received', 'received', 'closed', 'cancelled')),
    CONSTRAINT ck_po_amounts CHECK (subtotal >= 0 AND tax_amount >= 0 AND total_amount >= 0),
    CONSTRAINT ck_po_total CHECK (total_amount = subtotal + tax_amount),
    CONSTRAINT ck_po_delivery CHECK (expected_delivery_date IS NULL OR expected_delivery_date >= order_date)
);

CREATE INDEX IF NOT EXISTS ix_po_vendor ON purchase_orders (vendor_id);
CREATE INDEX IF NOT EXISTS ix_po_status ON purchase_orders (status);
-- Lookups by the PO number printed on an invoice ignore case and punctuation
CREATE INDEX IF NOT EXISTS ix_po_number_normalized
    ON purchase_orders (upper(regexp_replace(po_number, '[^A-Za-z0-9]', '', 'g')));

CREATE TABLE IF NOT EXISTS purchase_order_items (
    po_item_id SERIAL PRIMARY KEY,
    po_id      INTEGER        NOT NULL REFERENCES purchase_orders (po_id) ON DELETE CASCADE,
    line_no    INTEGER        NOT NULL,
    item_name  VARCHAR(300)   NOT NULL,
    quantity   NUMERIC(12, 3) NOT NULL,
    unit_price NUMERIC(14, 2) NOT NULL,
    line_total NUMERIC(14, 2) NOT NULL,
    CONSTRAINT uq_po_items_line UNIQUE (po_id, line_no),
    CONSTRAINT ck_po_items_line_no CHECK (line_no >= 1),
    CONSTRAINT ck_po_items_quantity CHECK (quantity > 0),
    CONSTRAINT ck_po_items_unit_price CHECK (unit_price >= 0),
    CONSTRAINT ck_po_items_line_total CHECK (line_total >= 0)
);

CREATE INDEX IF NOT EXISTS ix_po_items_po ON purchase_order_items (po_id);

-- ---------------------------------------------------------------
-- Goods received notes
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS goods_received_notes (
    grn_id          SERIAL PRIMARY KEY,
    grn_number      VARCHAR(50)  NOT NULL UNIQUE,
    po_id           INTEGER      NOT NULL REFERENCES purchase_orders (po_id) ON DELETE RESTRICT,
    received_date   DATE         NOT NULL,
    received_by     VARCHAR(100) NOT NULL,
    notes           TEXT,
    created_by_role VARCHAR(20),
    created_by_id   INTEGER,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_grn_po ON goods_received_notes (po_id);

CREATE TABLE IF NOT EXISTS grn_items (
    grn_item_id       SERIAL PRIMARY KEY,
    grn_id            INTEGER        NOT NULL REFERENCES goods_received_notes (grn_id) ON DELETE CASCADE,
    po_item_id        INTEGER        NOT NULL REFERENCES purchase_order_items (po_item_id) ON DELETE RESTRICT,
    quantity_received NUMERIC(12, 3) NOT NULL,
    quantity_rejected NUMERIC(12, 3) NOT NULL DEFAULT 0,
    CONSTRAINT uq_grn_items_line UNIQUE (grn_id, po_item_id),
    CONSTRAINT ck_grn_items_received CHECK (quantity_received >= 0),
    CONSTRAINT ck_grn_items_rejected CHECK (quantity_rejected >= 0 AND quantity_rejected <= quantity_received)
);

CREATE INDEX IF NOT EXISTS ix_grn_items_grn ON grn_items (grn_id);
CREATE INDEX IF NOT EXISTS ix_grn_items_po_item ON grn_items (po_item_id);

-- ---------------------------------------------------------------
-- Invoice <-> purchase order
-- ---------------------------------------------------------------
ALTER TABLE invoices
    -- PO number exactly as printed on the invoice (from extraction or the clerk)
    ADD COLUMN IF NOT EXISTS po_reference VARCHAR(50),
    -- The purchase order the invoice is matched against
    ADD COLUMN IF NOT EXISTS po_id INTEGER REFERENCES purchase_orders (po_id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS ix_invoices_po ON invoices (po_id);

-- ---------------------------------------------------------------
-- Ordered vs received per PO line (used by PO screens and,
-- in Phase 2, by get_goods_received() / three-way matching)
-- ---------------------------------------------------------------
CREATE OR REPLACE VIEW po_item_receipts AS
SELECT
    poi.po_item_id,
    poi.po_id,
    poi.line_no,
    poi.item_name,
    poi.quantity                                           AS quantity_ordered,
    poi.unit_price,
    poi.line_total,
    COALESCE(SUM(gi.quantity_received), 0)                 AS quantity_received,
    COALESCE(SUM(gi.quantity_rejected), 0)                 AS quantity_rejected,
    COALESCE(SUM(gi.quantity_received - gi.quantity_rejected), 0) AS quantity_accepted
FROM purchase_order_items poi
LEFT JOIN grn_items gi ON gi.po_item_id = poi.po_item_id
GROUP BY poi.po_item_id;
