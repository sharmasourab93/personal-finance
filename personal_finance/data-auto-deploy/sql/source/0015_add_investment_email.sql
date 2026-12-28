-- Consumer first. The first verified investment rows are Coin reports.
ALTER TABLE source.bookkeeper_tracker
    DROP CONSTRAINT bookkeeper_tracker_document_type_check,
    ADD CONSTRAINT bookkeeper_tracker_document_type_check
        CHECK (document_type IN ('STATEMENT','NOTIFICATION','INVESTMENT_EMAIL'));

COMMENT ON COLUMN source.bookkeeper_tracker.document_type IS
    'STATEMENT for PDFs, NOTIFICATION for alerts, INVESTMENT_EMAIL for structured reports.';

CREATE TABLE source.investment_source_tracker (
    statement_uuid uuid NOT NULL REFERENCES source.bookkeeper_tracker (statement_uuid),
    source_row_locator text NOT NULL,
    PRIMARY KEY (statement_uuid, source_row_locator),
    report_type text NOT NULL CHECK (report_type IN ('allotment','redemption')),
    received_at timestamptz NOT NULL,
    transaction_date date,
    fund text NOT NULL CHECK (btrim(fund) <> ''),
    folio text,
    settlement_type text,
    units numeric NOT NULL CHECK (units > 0 AND units < 'Infinity'::numeric),
    nav numeric NOT NULL CHECK (nav > 0 AND nav < 'Infinity'::numeric),
    amount numeric NOT NULL CHECK (amount >= 0 AND amount < 'Infinity'::numeric),
    stamp_duty numeric CHECK (stamp_duty >= 0 AND stamp_duty < 'Infinity'::numeric),
    exit_load numeric CHECK (exit_load >= 0 AND exit_load < 'Infinity'::numeric),
    stt numeric CHECK (stt >= 0 AND stt < 'Infinity'::numeric),
    raw_cells jsonb NOT NULL CHECK (jsonb_typeof(raw_cells) = 'array'),
    CHECK (CASE report_type WHEN 'allotment' THEN
        stamp_duty IS NOT NULL AND settlement_type IS NULL AND exit_load IS NULL AND stt IS NULL
        -- Older redemption reports print all three fields, current ones none.
        ELSE num_nonnulls(settlement_type, exit_load, stt) IN (0, 3)
             AND stamp_duty IS NULL AND folio IS NULL END)
);

CREATE FUNCTION source.guard_investment_email() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM source.bookkeeper_tracker
    WHERE statement_uuid = NEW.statement_uuid AND status = 'IN_PROGRESS'
        AND document_type = 'INVESTMENT_EMAIL' AND document_key IS NOT NULL
        AND lease_expires_at > clock_timestamp()
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Investment rows require an active investment email';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION source.guard_investment_email() FROM PUBLIC;
CREATE TRIGGER investment_email_guard BEFORE INSERT ON source.investment_source_tracker
    FOR EACH ROW EXECUTE FUNCTION source.guard_investment_email();
GRANT INSERT, SELECT (statement_uuid) ON source.investment_source_tracker TO bookkeeper_writer;
