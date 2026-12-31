-- A demerger moves cost without moving units, so a change may have no units,
-- and its cost may go down.
ALTER TABLE ledger.asset_entries
    DROP CONSTRAINT asset_entries_check1,
    DROP CONSTRAINT asset_entries_amount_check,
    ADD CONSTRAINT asset_entries_units_match_kind CHECK (
        CASE
            WHEN kind IN ('opening', 'buy', 'deposit', 'interest')
                THEN units > 0
            WHEN kind IN ('sell', 'withdrawal', 'charge') THEN units < 0
            ELSE units <> 0 OR (amount IS NOT NULL AND amount <> 0)
        END
    ),
    ADD CONSTRAINT asset_entries_amount_check CHECK (
        amount < 'Infinity'::numeric AND amount > '-Infinity'::numeric
        AND (amount >= 0 OR kind = 'change')
    );

-- The job adds entries and corrects its own. Assets stay with a person, and it
-- can still delete nothing.
GRANT INSERT, UPDATE ON ledger.asset_entries TO ledger_writer;
