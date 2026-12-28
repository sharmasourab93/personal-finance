-- Executions printed in a contract note. Equal partial fills are kept.
-- A future or an option has a contract name instead of an ISIN, and no
-- settlement date.
CREATE TABLE source.trade_source_tracker (
    statement_uuid uuid NOT NULL
        REFERENCES source.bookkeeper_tracker (statement_uuid),
    source_row_locator text NOT NULL
        CHECK (source_row_locator ~ '^[1-9][0-9]*$'),
    trade_date date NOT NULL,
    settlement_date date CHECK (settlement_date >= trade_date),
    isin text CHECK (isin ~ '^IN[A-Z0-9]{9}[0-9]$'),
    contract text CHECK (contract ~ '^[A-Z0-9&-]+(CE|PE|FUT)$'),
    side text NOT NULL CHECK (side IN ('B', 'S')),
    exchange text NOT NULL CHECK (exchange IN ('NSE', 'BSE')),
    order_number text NOT NULL,
    order_time time NOT NULL,
    trade_number text NOT NULL,
    trade_time time NOT NULL,
    quantity numeric NOT NULL CHECK (
        quantity > 0
        AND quantity < 'Infinity'::numeric
        AND quantity = trunc(quantity)
    ),
    rate numeric NOT NULL CHECK (rate > 0 AND rate < 'Infinity'::numeric),
    -- NULL if the note charges the brokerage as one amount.
    brokerage numeric CHECK (brokerage = 0),
    net_value numeric NOT NULL CHECK (
        net_value = quantity * rate * CASE side WHEN 'B' THEN -1 ELSE 1 END
    ),
    raw_cells jsonb NOT NULL CHECK (jsonb_typeof(raw_cells) = 'array'),
    PRIMARY KEY (statement_uuid, source_row_locator),
    CHECK ((isin IS NULL) <> (contract IS NULL)),
    CHECK ((isin IS NULL) = (settlement_date IS NULL))
);

-- Shared by the trade, charge and asset tables. A late worker cannot add rows
-- after its claim has expired or its statement has completed.
CREATE FUNCTION source.guard_investment_pdf() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1
    FROM source.bookkeeper_tracker
    WHERE statement_uuid = NEW.statement_uuid
      AND status = 'IN_PROGRESS'
      AND document_type = 'STATEMENT'
      AND document_key IS NOT NULL
      AND lease_expires_at > clock_timestamp()
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Investment rows require an active PDF claim';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION source.guard_investment_pdf() FROM PUBLIC;

CREATE TRIGGER trade_pdf_guard
    BEFORE INSERT ON source.trade_source_tracker
    FOR EACH ROW EXECUTE FUNCTION source.guard_investment_pdf();

GRANT INSERT, SELECT (statement_uuid)
    ON source.trade_source_tracker TO bookkeeper_writer;
