-- Units held and moved, as printed in a consolidated account statement.
-- A movement is never treated as a purchase. A NULL means "not printed".
CREATE TABLE source.asset_source_tracker (
    statement_uuid uuid NOT NULL
        REFERENCES source.bookkeeper_tracker (statement_uuid),
    source_row_locator text NOT NULL
        CHECK (source_row_locator ~ '^[1-9][0-9]*$'),
    kind text NOT NULL
        CHECK (kind IN (
            'holding', 'movement', 'pledge', 'fund_holding', 'fund_movement'
        )),
    -- The depository account, or the folio of a fund.
    account text NOT NULL CHECK (btrim(account) <> ''),
    isin text NOT NULL CHECK (isin ~ '^IN[A-Z0-9]{9}[0-9]$'),
    security text NOT NULL CHECK (btrim(security) <> ''),
    as_of date NOT NULL,
    units numeric CHECK (units >= 0 AND units < 'Infinity'::numeric),
    -- The printed market price, face value or NAV.
    price numeric CHECK (price >= 0 AND price < 'Infinity'::numeric),
    valuation numeric
        CHECK (valuation >= 0 AND valuation < 'Infinity'::numeric),
    opening numeric CHECK (opening >= 0 AND opening < 'Infinity'::numeric),
    credit numeric CHECK (credit > 0 AND credit < 'Infinity'::numeric),
    debit numeric CHECK (debit > 0 AND debit < 'Infinity'::numeric),
    closing numeric CHECK (closing >= 0 AND closing < 'Infinity'::numeric),
    reason text,
    raw_cells jsonb NOT NULL CHECK (jsonb_typeof(raw_cells) = 'array'),
    PRIMARY KEY (statement_uuid, source_row_locator),
    CONSTRAINT asset_fields_match_kind CHECK (
        CASE WHEN kind = 'movement' THEN
            num_nonnulls(units, price, valuation) = 0
            AND num_nonnulls(opening, closing, reason) = 3
            AND num_nonnulls(credit, debit) = 1
            AND closing = opening + coalesce(credit, -debit)
        -- A pledge leaves the units in the account.
        WHEN kind = 'pledge' THEN
            num_nonnulls(units, price, valuation) = 0
            AND num_nonnulls(opening, closing, reason) = 3
            AND num_nonnulls(credit, debit) = 1
            AND closing = opening
        -- A purchase or redemption at a printed price and amount.
        WHEN kind = 'fund_movement' THEN
            units IS NULL
            AND num_nonnulls(price, valuation) = 2
            AND num_nonnulls(opening, closing, reason) = 3
            AND num_nonnulls(credit, debit) = 1
            AND closing = opening + coalesce(credit, -debit)
        ELSE
            num_nonnulls(opening, credit, debit, closing, reason) = 0
            AND num_nonnulls(price, valuation) = 2
        END
    )
);

CREATE TRIGGER asset_pdf_guard
    BEFORE INSERT ON source.asset_source_tracker
    FOR EACH ROW EXECUTE FUNCTION source.guard_investment_pdf();

GRANT INSERT, SELECT (statement_uuid)
    ON source.asset_source_tracker TO bookkeeper_writer;
