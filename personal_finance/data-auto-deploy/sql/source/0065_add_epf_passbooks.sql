-- Reviewed: procedural code
--
-- EPF passbooks are read by BookKeeper. A newer passbook of the same year
-- repeats the older one, so only the rows that are not saved yet are added.
-- A saved row never changes, and keeps its transaction_id for the ledger.
-- PPF rows are still typed by hand.
ALTER TABLE source.retirement_transactions
    -- The passbook that first printed the row, and its position there. Both
    -- shares of a printed row have the same position.
    ADD COLUMN statement_uuid uuid
        REFERENCES source.bookkeeper_tracker (statement_uuid),
    ADD COLUMN source_row_locator text
        CHECK (source_row_locator ~ '^[1-9][0-9]*$'),
    -- A hash that tells the accounts of two employers apart.
    ADD COLUMN member_group text CHECK (member_group ~ '^[0-9a-f]{64}$'),
    ADD COLUMN passbook_year smallint,
    ADD COLUMN credited_on date,
    ADD CHECK (account = 'epf' OR member_group IS NULL),
    ADD CHECK ((member_group IS NULL) = (passbook_year IS NULL)),
    ADD CHECK (credited_on BETWEEN make_date(passbook_year, 4, 1)
                               AND make_date(passbook_year + 1, 3, 31)),
    ADD CHECK (credited_on IS NULL OR passbook_year IS NOT NULL),
    ADD CHECK (num_nonnulls(statement_uuid, source_row_locator) <> 1),
    ADD CHECK (statement_uuid IS NULL OR credited_on IS NOT NULL);

COMMENT ON COLUMN source.retirement_transactions.passbook_year IS
    'The year in which the financial year of the passbook starts, in April.';
COMMENT ON COLUMN source.retirement_transactions.credited_on IS
    'The printed date. A contribution has the last day of its wage month as transaction_date.';

-- A passbook can print a month twice, for example for a bonus. Only a typed
-- row is limited to one for each month.
DROP INDEX source.retirement_salary_month_idx;
CREATE UNIQUE INDEX retirement_salary_month_idx
    ON source.retirement_transactions (account, share, salary_month)
    WHERE salary_month IS NOT NULL AND statement_uuid IS NULL;
CREATE UNIQUE INDEX retirement_passbook_row_idx
    ON source.retirement_transactions (statement_uuid, source_row_locator, share)
    WHERE statement_uuid IS NOT NULL;

CREATE TRIGGER retirement_pdf_guard
    BEFORE INSERT ON source.retirement_transactions
    FOR EACH ROW WHEN (NEW.statement_uuid IS NOT NULL)
    EXECUTE FUNCTION source.guard_investment_pdf();

-- Add the rows of a passbook that are not saved yet. The caller rolls back
-- unless the answer is SAVED.
--   UNLINKED  A saved row does not say which passbook row it is. Adding rows
--             beside it could count it twice.
--   CONFLICT  The newer of two passbooks changed or lost a row.
CREATE FUNCTION source.add_passbook_rows(
    p_id uuid, p_member text, p_year integer, p_printed_at timestamp,
    p_rows jsonb
) RETURNS text LANGUAGE plpgsql AS $$
DECLARE
    added integer;
    printed integer;
    saved integer;
BEGIN
    PERFORM pg_advisory_xact_lock(5, hashtext(p_member));

    IF EXISTS (
        SELECT 1 FROM source.retirement_transactions
        WHERE account = 'epf'
          AND (member_group IS NULL
               OR (member_group = p_member AND passbook_year = p_year
                   AND credited_on IS NULL))
    ) THEN RETURN 'UNLINKED'; END IF;

    WITH shares AS (
        SELECT r.source_row_locator, r.kind, r.wage_month, r.credited_on,
               r.description, s.share, s.amount
        FROM jsonb_to_recordset(p_rows) AS r(
            source_row_locator text, kind text, wage_month date,
            credited_on date, description text, employee numeric,
            employer numeric
        )
        CROSS JOIN LATERAL (VALUES
            ('employee', r.employee), ('employer', r.employer)
        ) AS s(share, amount)
        WHERE s.amount <> 0
    ), numbered AS (
        -- Equal rows are counted, so a second equal row is also added.
        SELECT *, row_number() OVER (
            PARTITION BY kind, wage_month, credited_on, share, amount
            ORDER BY source_row_locator::integer
        ) AS copy
        FROM shares
    ), known AS (
        SELECT kind, salary_month, credited_on, share, amount, row_number() OVER (
            PARTITION BY kind, salary_month, credited_on, share, amount
        ) AS copy
        FROM source.retirement_transactions
        WHERE member_group = p_member AND passbook_year = p_year
    )
    INSERT INTO source.retirement_transactions (
        account, transaction_date, salary_month, kind, share, amount, notes,
        statement_uuid, source_row_locator, member_group, passbook_year,
        credited_on
    )
    SELECT 'epf',
           coalesce((n.wage_month + interval '1 month' - interval '1 day')::date,
               n.credited_on),
           n.wage_month, n.kind, n.share, n.amount, n.description,
           p_id, n.source_row_locator, p_member, p_year, n.credited_on
    FROM numbered AS n
    WHERE NOT EXISTS (
        SELECT 1 FROM known AS k
        WHERE (k.kind, k.credited_on, k.share, k.amount, k.copy)
              = (n.kind, n.credited_on, n.share, n.amount, n.copy)
          AND k.salary_month IS NOT DISTINCT FROM n.wage_month
    )
    ORDER BY n.source_row_locator::integer, n.share;
    GET DIAGNOSTICS added = ROW_COUNT;

    -- An older copy can arrive late. It must not know more than the newer one.
    IF EXISTS (
        SELECT 1 FROM source.bookkeeper_tracker
        WHERE status = 'COMPLETED' AND statement_type = 'epf_passbook'
          AND statement_metadata ->> 'account_group' = p_member
          AND statement_metadata ->> 'financial_year' = p_year::text
          AND (statement_metadata ->> 'printed_at')::timestamp > p_printed_at
    ) THEN
        RETURN CASE WHEN added = 0 THEN 'SAVED' ELSE 'CONFLICT' END;
    END IF;

    -- Every missing row is in now. One row more was saved and is not printed.
    SELECT coalesce(sum((employee <> 0)::integer + (employer <> 0)::integer), 0)
    INTO printed
    FROM jsonb_to_recordset(p_rows) AS r(employee numeric, employer numeric);
    SELECT count(*) INTO saved FROM source.retirement_transactions
    WHERE member_group = p_member AND passbook_year = p_year;
    RETURN CASE WHEN saved = printed THEN 'SAVED' ELSE 'CONFLICT' END;
END;
$$;

REVOKE ALL ON FUNCTION
    source.add_passbook_rows(uuid, text, integer, timestamp, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
    source.add_passbook_rows(uuid, text, integer, timestamp, jsonb)
    TO bookkeeper_writer;
GRANT SELECT (account, member_group, passbook_year, credited_on, kind,
              salary_month, share, amount, statement_uuid),
      INSERT (account, transaction_date, salary_month, kind, share, amount,
              notes, statement_uuid, source_row_locator, member_group,
              passbook_year, credited_on)
    ON source.retirement_transactions TO bookkeeper_writer;

-- Compare the whole month of an employer with its slip, because a passbook can
-- print it in two rows. A passbook row finds the slip by its month, if there is only one.
CREATE OR REPLACE VIEW source.v_epf_salary_check AS
WITH slips AS (
    SELECT b.statement_uuid, b.statement_period_start AS month,
           count(*) OVER (PARTITION BY b.statement_period_start) AS in_month,
           sum(s.amount) FILTER (WHERE s.kind = 'deduction') AS employee,
           sum(s.amount) FILTER (WHERE s.kind = 'employer') AS employer
    FROM source.salary_source_tracker AS s
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE s.category = 'provident_fund'
    GROUP BY b.statement_uuid, b.statement_period_start
), months AS (
    SELECT t.salary_month, t.share, t.amount, t.sheet_amount, t.notes,
           t.member_group,
           coalesce(t.salary_statement_uuid, m.statement_uuid)
               AS salary_statement_uuid
    FROM source.retirement_transactions AS t
    LEFT JOIN slips AS m ON t.statement_uuid IS NOT NULL
        AND m.month = t.salary_month AND m.in_month = 1
    WHERE t.salary_month IS NOT NULL
)
SELECT t.salary_month, t.share, sum(t.amount) AS amount,
       CASE t.share WHEN 'employee' THEN s.employee ELSE s.employer END
           AS slip_amount,
       sum(t.sheet_amount) AS sheet_amount,
       sum(t.amount) - coalesce(sum(t.sheet_amount), 0) AS change_from_sheet,
       t.salary_statement_uuid, string_agg(t.notes, '; ') AS notes
FROM months AS t
LEFT JOIN slips AS s ON s.statement_uuid = t.salary_statement_uuid
GROUP BY t.salary_month, t.share, t.member_group, t.salary_statement_uuid,
         s.employee, s.employer;
