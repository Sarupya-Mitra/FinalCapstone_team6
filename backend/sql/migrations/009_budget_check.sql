-- 009: 'budget' check type (an invoice that takes its cost center over budget).
ALTER TABLE invoice_checks DROP CONSTRAINT IF EXISTS ck_checks_type;
ALTER TABLE invoice_checks
    ADD CONSTRAINT ck_checks_type CHECK (check_type IN (
        'duplicate', 'line_total', 'invoice_total', 'missing_field', 'text_readable',
        'vendor_verification', 'po_match', 'three_way_match',
        'semantic_duplicate', 'anomaly', 'authenticity',
        'policy',
        'budget'
    ));
