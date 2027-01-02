-- Employer names, and salary slips that print no amount for the year to date.

-- One row for each employer. The names are typed in the database only.
CREATE TABLE source.employers (
    employer_group text PRIMARY KEY CHECK (employer_group ~ '^[0-9a-f]{64}$'),
    name text NOT NULL CHECK (btrim(name) <> '')
);

-- An earning or a deduction still needs its amount.
ALTER TABLE source.salary_source_tracker
    DROP CONSTRAINT salary_fields_match_kind,
    ADD CONSTRAINT salary_fields_match_kind CHECK (
        CASE WHEN kind = 'employer' THEN num_nonnulls(amount, year_to_date) > 0
             ELSE amount IS NOT NULL END
    );

-- As in 0020, but with the name of the employer when it is known.
CREATE OR REPLACE VIEW source.v_salary_by_month AS
WITH slips AS (
    SELECT statement_uuid, statement_period_start AS month,
           statement_metadata ->> 'employer_group' AS employer_group,
           (statement_metadata ->> 'net_pay')::numeric AS net_pay
    FROM source.bookkeeper_tracker
    WHERE status = 'COMPLETED' AND statement_type = 'salary_slip'
), numbered AS (
    SELECT employer_group,
           'Employer ' || row_number() OVER (ORDER BY min(month), employer_group)
               AS label
    FROM slips GROUP BY employer_group
), employers AS (
    SELECT n.employer_group, coalesce(e.name, n.label) AS employer
    FROM numbered AS n LEFT JOIN source.employers AS e USING (employer_group)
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
