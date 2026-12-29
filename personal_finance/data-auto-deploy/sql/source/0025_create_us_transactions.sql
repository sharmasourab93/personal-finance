-- Every movement of the US investment account. Purchases, sales, dividends and
-- deposits come from its emails. Older rows, tax and interest are typed by
-- hand from a private file that is never added to this repository.
CREATE TABLE source.us_transactions (
    -- NULL for a row typed by hand.
    statement_uuid uuid REFERENCES source.bookkeeper_tracker (statement_uuid),
    source_row_locator text NOT NULL CHECK (btrim(source_row_locator) <> ''),
    kind text NOT NULL CHECK (kind IN ('buy', 'sell', 'dividend', 'tax',
        'interest', 'lending', 'deposit', 'withdrawal')),
    -- In Indian time, as the emails print it.
    transaction_date date NOT NULL,
    executed_at timestamptz,
    -- A recurring order prints only the name of the fund.
    symbol text CHECK (symbol ~ '^[A-Z][A-Z0-9.]*$'),
    name text CHECK (btrim(name) <> ''),
    units numeric CHECK (units > 0 AND units < 'Infinity'::numeric),
    -- For one unit. For a dividend, what each unit paid.
    price numeric CHECK (price > 0 AND price < 'Infinity'::numeric),
    -- Always positive: the kind gives the direction. A purchase includes fees.
    amount numeric NOT NULL CHECK (amount > 0 AND amount < 'Infinity'::numeric),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    raw_cells jsonb CHECK (jsonb_typeof(raw_cells) = 'array'),
    -- The bank debit that paid for a deposit.
    bank_record_id bigint UNIQUE
        REFERENCES source.source_tracker (source_record_id),
    notes text,
    UNIQUE NULLS NOT DISTINCT (statement_uuid, source_row_locator),
    CHECK (kind NOT IN ('buy', 'sell') OR (units IS NOT NULL
        AND price IS NOT NULL AND num_nonnulls(symbol, name) > 0)),
    CHECK (kind IN ('buy', 'sell') OR units IS NULL),
    CHECK (kind IN ('buy', 'sell', 'dividend') OR price IS NULL),
    CHECK (kind <> 'dividend' OR symbol IS NOT NULL),
    CHECK (kind IN ('buy', 'sell', 'dividend', 'tax')
        OR num_nonnulls(symbol, name) = 0),
    CHECK (kind = 'deposit' OR bank_record_id IS NULL),
    CHECK (statement_uuid IS NULL OR raw_cells IS NOT NULL)
);

CREATE TRIGGER us_transactions_guard BEFORE INSERT ON source.us_transactions
    FOR EACH ROW WHEN (NEW.statement_uuid IS NOT NULL)
    EXECUTE FUNCTION source.guard_investment_email();
GRANT INSERT, SELECT (statement_uuid) ON source.us_transactions
    TO bookkeeper_writer;

-- Units of each fund. A row without a symbol takes it from the rows with the
-- same name. If none or several match, the row stays on its own line.
CREATE VIEW source.v_us_holdings AS
WITH rows AS (
    SELECT *, regexp_replace(upper(name), '[^A-Z0-9]', '', 'g') AS name_key
    FROM source.us_transactions
    WHERE kind IN ('buy', 'sell', 'dividend', 'tax')
), known AS (
    SELECT name_key, min(symbol) AS symbol
    FROM rows
    WHERE symbol IS NOT NULL AND name_key <> ''
    GROUP BY name_key
    HAVING count(DISTINCT symbol) = 1
), named AS (
    SELECT coalesce(r.symbol, k.symbol) AS fund_symbol, r.*
    FROM rows r LEFT JOIN known k USING (name_key)
)
SELECT fund_symbol AS symbol,
       CASE WHEN fund_symbol IS NULL THEN name END AS unmatched_name,
       currency,
       coalesce(sum(CASE kind WHEN 'buy' THEN units WHEN 'sell' THEN -units END),
           0) AS units,
       coalesce(sum(amount) FILTER (WHERE kind = 'buy'), 0) AS bought,
       coalesce(sum(amount) FILTER (WHERE kind = 'sell'), 0) AS sold,
       coalesce(sum(amount) FILTER (WHERE kind = 'dividend'), 0) AS dividends,
       coalesce(sum(amount) FILTER (WHERE kind = 'tax'), 0) AS tax,
       max(transaction_date) AS last_date
FROM named
WHERE kind <> 'tax' OR fund_symbol IS NOT NULL
GROUP BY 1, 2, 3;

-- Cash in the account. The emails leave out tax, interest and lending income,
-- so the cash is an estimate until the yearly file is typed in.
CREATE VIEW source.v_us_cash AS
WITH taxed AS (
    SELECT currency, max(transaction_date) AS tax_known_to
    FROM source.us_transactions WHERE kind = 'tax' GROUP BY currency
)
SELECT u.currency,
       sum(CASE WHEN u.kind IN ('buy', 'tax', 'withdrawal') THEN -u.amount
                ELSE u.amount END) AS cash,
       t.tax_known_to,
       coalesce(sum(u.amount) FILTER (WHERE u.kind = 'dividend'
           AND (t.tax_known_to IS NULL
                OR u.transaction_date > t.tax_known_to)), 0)
           AS dividends_without_tax
FROM source.us_transactions u LEFT JOIN taxed t USING (currency)
GROUP BY u.currency, t.tax_known_to;
