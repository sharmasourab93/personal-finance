-- Earnings, deductions and employer contributions printed in a salary slip.
-- A row holds one printed line. Totals and net pay are in the statement
-- metadata. The employer and the employee are never stored.
CREATE TABLE source.salary_source_tracker (
    statement_uuid uuid NOT NULL
        REFERENCES source.bookkeeper_tracker (statement_uuid),
    source_row_locator text NOT NULL
        CHECK (source_row_locator ~ '^[1-9][0-9]*$'),
    month date NOT NULL CHECK (extract(day FROM month) = 1),
    kind text NOT NULL CHECK (kind IN ('earning', 'deduction', 'employer')),
    -- NULL when the label is not a common one. A person reviews those.
    category text CHECK (category IN (
        'basic', 'house_rent', 'allowance', 'reimbursement', 'bonus',
        'provident_fund', 'pension', 'income_tax', 'professional_tax',
        'welfare_fund'
    )),
    description text NOT NULL CHECK (btrim(description) <> ''),
    -- A recovery can be negative.
    amount numeric
        CHECK (amount > '-Infinity'::numeric AND amount < 'Infinity'::numeric),
    year_to_date numeric
        CHECK (year_to_date > '-Infinity'::numeric
               AND year_to_date < 'Infinity'::numeric),
    raw_cells jsonb NOT NULL CHECK (jsonb_typeof(raw_cells) = 'array'),
    PRIMARY KEY (statement_uuid, source_row_locator),
    -- Some slips print an employer contribution only for the year to date.
    CONSTRAINT salary_fields_match_kind CHECK (
        CASE WHEN kind = 'employer' THEN num_nonnulls(amount, year_to_date) > 0
             ELSE num_nonnulls(amount, year_to_date) = 2 END
    )
);

CREATE TRIGGER salary_pdf_guard
    BEFORE INSERT ON source.salary_source_tracker
    FOR EACH ROW EXECUTE FUNCTION source.guard_investment_pdf();

GRANT INSERT, SELECT (statement_uuid)
    ON source.salary_source_tracker TO bookkeeper_writer;

-- One row for each slip. Net pay is the salary credit in the bank statement,
-- so never add the two together.
CREATE VIEW source.v_salary_by_month AS
WITH slips AS (
    SELECT statement_uuid, statement_period_start AS month,
           statement_metadata ->> 'employer_group' AS employer_group,
           (statement_metadata ->> 'net_pay')::numeric AS net_pay
    FROM source.bookkeeper_tracker
    WHERE status = 'COMPLETED' AND statement_type = 'salary_slip'
), employers AS (
    SELECT employer_group,
           'Employer ' || row_number() OVER (ORDER BY min(month), employer_group)
               AS employer
    FROM slips GROUP BY employer_group
), sums AS (
    SELECT statement_uuid,
           sum(amount) FILTER (WHERE kind = 'earning') AS gross,
           sum(amount) FILTER (WHERE kind = 'deduction') AS deductions,
           sum(amount) FILTER (WHERE kind = 'deduction' AND category = 'provident_fund') AS provident_fund,
           sum(amount) FILTER (WHERE kind = 'deduction' AND category = 'pension') AS pension,
           sum(amount) FILTER (WHERE kind = 'deduction' AND category = 'income_tax') AS income_tax,
           sum(amount) FILTER (WHERE kind = 'deduction' AND category = 'professional_tax') AS professional_tax,
           sum(amount) FILTER (WHERE kind = 'deduction' AND coalesce(category, '') NOT IN
               ('provident_fund', 'pension', 'income_tax', 'professional_tax')) AS other_deductions
    FROM source.salary_source_tracker GROUP BY statement_uuid
)
SELECT s.statement_uuid, s.month,
       extract(year FROM s.month - interval '3 months')::integer AS financial_year,
       e.employer, coalesce(t.gross, 0) AS gross,
       coalesce(t.provident_fund, 0) AS provident_fund,
       coalesce(t.pension, 0) AS pension,
       coalesce(t.income_tax, 0) AS income_tax,
       coalesce(t.professional_tax, 0) AS professional_tax,
       coalesce(t.other_deductions, 0) AS other_deductions,
       coalesce(t.deductions, 0) AS total_deductions, s.net_pay
FROM slips AS s
JOIN employers AS e USING (employer_group)
LEFT JOIN sums AS t USING (statement_uuid);

COMMENT ON COLUMN source.v_salary_by_month.financial_year IS
    'The year in which the financial year starts, in April.';

CREATE VIEW source.v_salary_by_year AS
SELECT financial_year, employer, count(*) AS months, sum(gross) AS gross,
       sum(provident_fund) AS provident_fund, sum(pension) AS pension,
       sum(income_tax) AS income_tax, sum(professional_tax) AS professional_tax,
       sum(other_deductions) AS other_deductions,
       sum(total_deductions) AS total_deductions, sum(net_pay) AS net_pay
FROM source.v_salary_by_month
GROUP BY financial_year, employer;
