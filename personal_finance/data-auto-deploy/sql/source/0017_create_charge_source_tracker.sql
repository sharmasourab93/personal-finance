-- Charges printed for a contract note segment. They are not split per trade.
CREATE TABLE source.charge_source_tracker (
    statement_uuid uuid NOT NULL
        REFERENCES source.bookkeeper_tracker (statement_uuid),
    source_row_locator text NOT NULL
        CHECK (source_row_locator ~ '^[1-9][0-9]*$'),
    component text NOT NULL CHECK (btrim(component) <> ''),
    scope text NOT NULL CHECK (scope = 'segment'),
    segment text NOT NULL CHECK (btrim(segment) <> ''),
    amount numeric NOT NULL
        CHECK (amount <= 0 AND amount > '-Infinity'::numeric),
    raw_cells jsonb NOT NULL CHECK (jsonb_typeof(raw_cells) = 'array'),
    PRIMARY KEY (statement_uuid, source_row_locator)
);

CREATE TRIGGER charge_pdf_guard
    BEFORE INSERT ON source.charge_source_tracker
    FOR EACH ROW EXECUTE FUNCTION source.guard_investment_pdf();

GRANT INSERT, SELECT (statement_uuid)
    ON source.charge_source_tracker TO bookkeeper_writer;
