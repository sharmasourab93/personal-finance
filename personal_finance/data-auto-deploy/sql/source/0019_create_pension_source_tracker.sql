-- Contributions, unit movements and holdings printed in a pension statement.
-- An allotment is the split of a receipt, so never add the two together.
CREATE TABLE source.pension_source_tracker (
    statement_uuid uuid NOT NULL
        REFERENCES source.bookkeeper_tracker (statement_uuid),
    source_row_locator text NOT NULL
        CHECK (source_row_locator ~ '^[1-9][0-9]*$'),
    kind text NOT NULL
        CHECK (kind IN ('receipt', 'allotment', 'charge', 'holding')),
    tier smallint NOT NULL CHECK (tier IN (1, 2)),
    -- The asset class letter follows a scheme when its printed name changes.
    scheme text CHECK (scheme IN ('E', 'C', 'G', 'A')),
    scheme_name text CHECK (btrim(scheme_name) <> ''),
    as_of date NOT NULL,
    description text CHECK (btrim(description) <> ''),
    employee_amount numeric
        CHECK (employee_amount >= 0 AND employee_amount < 'Infinity'::numeric),
    employer_amount numeric
        CHECK (employer_amount >= 0 AND employer_amount < 'Infinity'::numeric),
    amount numeric NOT NULL
        CHECK (amount > '-Infinity'::numeric AND amount < 'Infinity'::numeric),
    nav numeric CHECK (nav > 0 AND nav < 'Infinity'::numeric),
    units numeric
        CHECK (units > '-Infinity'::numeric AND units < 'Infinity'::numeric),
    raw_cells jsonb NOT NULL CHECK (jsonb_typeof(raw_cells) = 'array'),
    PRIMARY KEY (statement_uuid, source_row_locator),
    CONSTRAINT pension_fields_match_kind CHECK (
        CASE WHEN kind = 'receipt' THEN
            num_nonnulls(scheme, scheme_name, nav, units) = 0
            AND num_nonnulls(description, employee_amount, employer_amount) = 3
            AND amount > 0
            AND amount = employee_amount + employer_amount
        ELSE
            num_nonnulls(scheme, scheme_name, nav, units) = 4
            AND num_nonnulls(employee_amount, employer_amount) = 0
            AND (description IS NULL) = (kind = 'holding')
            AND CASE WHEN kind = 'charge' THEN amount <= 0 AND units <= 0
                     ELSE amount >= 0 AND units >= 0 END
        END
    )
);

CREATE TRIGGER pension_pdf_guard
    BEFORE INSERT ON source.pension_source_tracker
    FOR EACH ROW EXECUTE FUNCTION source.guard_investment_pdf();

GRANT INSERT, SELECT (statement_uuid)
    ON source.pension_source_tracker TO bookkeeper_writer;

-- An annual statement repeats the rows of its monthly statements. Count each
-- movement once: use the annual rows of a tier for a year that has them.
CREATE VIEW source.v_pension_movements AS
WITH entries AS (
    SELECT p.*,
           b.statement_metadata ->> 'account_group' AS account_group,
           b.statement_metadata ->> 'frequency' AS frequency,
           extract(year FROM p.as_of - interval '3 months')::integer
               AS financial_year
    FROM source.pension_source_tracker AS p
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE b.status = 'COMPLETED'
)
SELECT e.statement_uuid, e.source_row_locator, e.account_group, e.frequency,
       e.financial_year, e.kind, e.tier, e.scheme, e.scheme_name, e.as_of,
       e.description, e.employee_amount, e.employer_amount, e.amount, e.nav,
       e.units
FROM entries AS e
WHERE e.kind <> 'holding'
  AND (e.frequency = 'annual' OR NOT EXISTS (
      SELECT 1 FROM entries AS a
      WHERE a.frequency = 'annual'
        AND a.account_group = e.account_group
        AND a.tier = e.tier
        AND a.financial_year = e.financial_year
  ));

COMMENT ON COLUMN source.v_pension_movements.financial_year IS
    'The year in which the financial year starts, in April.';
