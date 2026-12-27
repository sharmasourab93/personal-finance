-- Tell email alerts apart from statements in the shared tracker. Apply before
-- deploying a BookKeeper that sets document_type. The default keeps existing
-- rows and the previous BookKeeper working.
ALTER TABLE source.bookkeeper_tracker
    ADD COLUMN document_type text NOT NULL DEFAULT 'STATEMENT'
        CONSTRAINT bookkeeper_tracker_document_type_check
        CHECK (document_type IN ('STATEMENT', 'NOTIFICATION'));

COMMENT ON COLUMN source.bookkeeper_tracker.document_type IS
    'STATEMENT revisions own source_tracker rows. NOTIFICATION revisions own at most one transaction_notifications row.';
