-- Income, spending and investing by month and by year, one row for each.
-- Built from v_breakdown, so the same rows count here and there.
CREATE VIEW analytics.v_summary_lines AS
SELECT financial_year, month, currency, amount + amount_in_alerts AS amount,
       amount_in_alerts, category, sub_category, type,
       CASE
           WHEN type = 'income' THEN 'Income'
           WHEN type IN ('expense', 'refund') THEN 'Expenses'
           WHEN type = 'loan repayment' THEN 'Loan'
           -- The bank moves this money in and out by itself, so it would hide
           -- what was really invested.
           WHEN type IN ('investment', 'redemption')
                AND category = 'Fixed deposits' AND sub_category = 'Emergency'
               THEN 'Emergency deposits'
           WHEN type IN ('investment', 'redemption') THEN 'Investments'
           WHEN type = 'transfer' THEN 'Lent and borrowed'
           WHEN type IN ('other', 'not decided') THEN 'Not classified'
           ELSE 'Own accounts and cash'
       END AS section,
       -- Money that comes back lowers its section.
       CASE WHEN type IN ('refund', 'redemption', 'deposit')
            THEN -1 ELSE 1 END AS sign
FROM analytics.v_breakdown
WHERE level = 'sub-category';

COMMENT ON VIEW analytics.v_summary_lines IS
    'The lines behind the summaries. An empty month is the whole year.';

CREATE VIEW analytics.v_monthly_summary AS
SELECT financial_year, month, currency,
       coalesce(sum(amount) FILTER (WHERE section = 'Income'), 0) AS income,
       coalesce(sum(sign * amount) FILTER (WHERE section = 'Expenses'), 0)
           AS expenses,
       coalesce(sum(sign * amount_in_alerts)
                FILTER (WHERE section = 'Expenses'), 0) AS expenses_in_alerts,
       coalesce(sum(CASE section WHEN 'Income' THEN amount
                                 WHEN 'Expenses' THEN -sign * amount END), 0)
           AS saved,
       coalesce(sum(amount) FILTER (WHERE section = 'Loan'), 0) AS loan_repaid,
       coalesce(sum(amount) FILTER (WHERE section = 'Investments'
                                      AND type = 'investment'), 0) AS invested,
       coalesce(sum(amount) FILTER (WHERE section = 'Investments'
                                      AND type = 'redemption'), 0) AS redeemed,
       coalesce(sum(sign * amount) FILTER (WHERE section = 'Investments'), 0)
           AS net_invested,
       coalesce(sum(sign * amount)
                FILTER (WHERE section = 'Emergency deposits'), 0)
           AS net_emergency_deposits,
       coalesce(sum(amount) FILTER (WHERE section = 'Lent and borrowed'), 0)
           AS net_lent,
       -- Apart, because money in and money out would hide each other.
       coalesce(-sum(amount) FILTER (WHERE section = 'Not classified'
                                       AND amount < 0), 0)
           AS not_classified_in,
       coalesce(sum(amount) FILTER (WHERE section = 'Not classified'
                                      AND amount > 0), 0)
           AS not_classified_out
FROM analytics.v_summary_lines
WHERE month IS NOT NULL
GROUP BY financial_year, month, currency
ORDER BY month DESC, currency;

COMMENT ON COLUMN analytics.v_monthly_summary.saved IS
    'Income less expenses. Loan principal and investments are not expenses.';

CREATE VIEW analytics.v_yearly_summary AS
SELECT financial_year, currency, count(*) AS months,
       sum(income) AS income, sum(expenses) AS expenses,
       sum(expenses_in_alerts) AS expenses_in_alerts, sum(saved) AS saved,
       sum(loan_repaid) AS loan_repaid, sum(invested) AS invested,
       sum(redeemed) AS redeemed, sum(net_invested) AS net_invested,
       sum(net_emergency_deposits) AS net_emergency_deposits,
       sum(net_lent) AS net_lent,
       sum(not_classified_in) AS not_classified_in,
       sum(not_classified_out) AS not_classified_out
FROM analytics.v_monthly_summary
GROUP BY financial_year, currency
ORDER BY financial_year DESC, currency;

-- One line for each category, with a column for each month of the financial
-- year. The payslip lines explain the salary and are not added to the income.
-- An empty item is the total of its line, and an empty line the total of its
-- section.
CREATE VIEW analytics.v_yearly_sheet AS
WITH slips AS (
    SELECT 'FY' || s.financial_year || '-'
               || right((s.financial_year + 1)::text, 2) AS financial_year,
           s.month, p.line,
           coalesce(initcap(replace(t.category, '_', ' ')),
                    initcap(t.description)) AS item,
           t.amount
    FROM source.v_salary_by_month AS s
    JOIN source.salary_source_tracker AS t USING (statement_uuid)
    JOIN (VALUES ('earning', 'Gross pay'), ('deduction', 'Deductions'),
                 ('employer', 'Paid by the employer')) AS p (kind, line)
      ON p.kind = t.kind
    UNION ALL
    SELECT 'FY' || financial_year || '-'
               || right((financial_year + 1)::text, 2),
           month, 'Net pay', 'Net pay', net_pay
    FROM source.v_salary_by_month
), lines AS (
    SELECT financial_year, month, 'INR' AS currency, 'Payslip' AS section,
           line, item, amount
    FROM slips
    UNION ALL
    SELECT financial_year, month, currency, section, category, sub_category,
           sign * amount
    FROM analytics.v_summary_lines
    WHERE month IS NOT NULL AND section <> 'Own accounts and cash'
), months AS (
    SELECT lines.*, extract(month FROM month)::integer AS m FROM lines
)
SELECT financial_year, currency, section, line, item,
       sum(amount) FILTER (WHERE m = 4) AS apr,
       sum(amount) FILTER (WHERE m = 5) AS may,
       sum(amount) FILTER (WHERE m = 6) AS jun,
       sum(amount) FILTER (WHERE m = 7) AS jul,
       sum(amount) FILTER (WHERE m = 8) AS aug,
       sum(amount) FILTER (WHERE m = 9) AS sep,
       sum(amount) FILTER (WHERE m = 10) AS oct,
       sum(amount) FILTER (WHERE m = 11) AS nov,
       sum(amount) FILTER (WHERE m = 12) AS dec,
       sum(amount) FILTER (WHERE m = 1) AS jan,
       sum(amount) FILTER (WHERE m = 2) AS feb,
       sum(amount) FILTER (WHERE m = 3) AS mar,
       sum(amount) AS total
FROM months
GROUP BY financial_year, currency, section, ROLLUP (line, item)
-- The lines of a payslip do not add up to one number, and net pay has no items.
HAVING NOT (section = 'Payslip' AND grouping(line) = 1)
   AND NOT (section = 'Payslip' AND line = 'Net pay' AND grouping(item) = 0)
ORDER BY financial_year DESC, currency,
         array_position(ARRAY['Payslip', 'Income', 'Expenses', 'Loan',
                              'Investments', 'Emergency deposits',
                              'Lent and borrowed', 'Not classified'], section),
         array_position(ARRAY['Gross pay', 'Deductions', 'Net pay',
                              'Paid by the employer'], line),
         line NULLS FIRST, item NULLS FIRST;
