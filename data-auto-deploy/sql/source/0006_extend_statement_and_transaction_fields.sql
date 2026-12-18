-- A statement can be claimed before its PDF has been read.
ALTER TABLE source.bookkeeper_tracker
    ADD COLUMN institution_code text,
    ADD COLUMN statement_type text,
    ADD COLUMN statement_period_start date,
    ADD COLUMN statement_period_end date,
    ADD COLUMN statement_metadata jsonb,
    ADD CONSTRAINT bookkeeper_tracker_period_check
        CHECK (statement_period_start <= statement_period_end),
    ADD CONSTRAINT bookkeeper_tracker_metadata_check
        CHECK (jsonb_typeof(statement_metadata) = 'object');

COMMENT ON COLUMN source.bookkeeper_tracker.statement_metadata IS
    'Statement summaries and rewards. Reserve reported_debit_total, reported_credit_total and reported_transaction_count for independently printed figures.';

-- These details belong to individual transactions and vary by reader.
ALTER TABLE source.source_tracker
    ADD COLUMN reference_number text,
    ADD COLUMN running_balance numeric
        CHECK (running_balance > '-Infinity'::numeric AND running_balance < 'Infinity'::numeric),
    ADD COLUMN value_date date,
    ADD COLUMN transaction_time time without time zone,
    ADD COLUMN source_page_number integer CHECK (source_page_number > 0);

COMMENT ON COLUMN source.source_tracker.reference_number IS
    'Institution-provided reference, cheque number or serial number. May repeat.';
COMMENT ON COLUMN source.source_tracker.running_balance IS
    'Account balance after this transaction. Overdrafts may be negative.';
COMMENT ON COLUMN source.source_tracker.value_date IS
    'Financial effective date, distinct from transaction_date and posted_date.';
COMMENT ON COLUMN source.source_tracker.source_page_number IS
    'One-based PDF page number, independent of the statement-wide row locator.';
