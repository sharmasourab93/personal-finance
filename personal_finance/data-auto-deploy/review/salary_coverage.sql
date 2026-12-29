-- Run after 0020. Five read-only results that contain no amounts. The fourth
-- prints pay labels, so keep it private.
SELECT coalesce(b.statement_type, original.statement_type, 'unclassified') AS family,
       b.status, count(*) AS documents
FROM source.bookkeeper_tracker AS b
LEFT JOIN source.bookkeeper_tracker AS original
       ON b.duplicate_of = original.statement_uuid
WHERE b.s3_key LIKE '%/salary/%'
GROUP BY 1, 2 ORDER BY 1, 2;

-- Months between the first and the last slip that have none.
WITH slips AS (
    SELECT statement_period_start AS month FROM source.bookkeeper_tracker
    WHERE status = 'COMPLETED' AND statement_type = 'salary_slip'
)
SELECT expected::date AS missing_month
FROM generate_series((SELECT min(month) FROM slips)::timestamp,
                     (SELECT max(month) FROM slips)::timestamp,
                     interval '1 month') AS expected
WHERE expected::date NOT IN (SELECT month FROM slips)
ORDER BY missing_month;

-- Slips whose lines for the year to date do not add up to the printed total.
SELECT statement_period_start AS month
FROM source.bookkeeper_tracker
WHERE status = 'COMPLETED' AND statement_type = 'salary_slip'
  AND statement_metadata ->> 'year_to_date_check' = 'MISMATCH'
ORDER BY month;

-- Labels without a category.
SELECT s.kind, s.description, count(*) AS row_count
FROM source.salary_source_tracker AS s
JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
WHERE b.status = 'COMPLETED' AND s.category IS NULL
GROUP BY 1, 2 ORDER BY 1, 2;

-- Lines whose amount for the year to date did not grow by the amount of the
-- month. A missing slip also shows here. The printed totals cannot be used for
-- this, because a slip leaves out a line that was not paid in its month.
WITH lines AS (
    SELECT s.month, s.kind, s.description, max(s.category) AS category,
           b.statement_metadata ->> 'employer_group' AS employer_group,
           extract(year FROM s.month - interval '3 months')::integer
               AS financial_year,
           sum(s.amount) AS amount, sum(s.year_to_date) AS year_to_date
    FROM source.salary_source_tracker AS s
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE b.status = 'COMPLETED' AND s.kind <> 'employer'
    GROUP BY s.statement_uuid, s.month, s.kind, s.description, 5
), steps AS (
    SELECT *, year_to_date - lag(year_to_date) OVER (
        PARTITION BY employer_group, financial_year, kind, description
        ORDER BY month) AS growth
    FROM lines
)
SELECT month, kind, category
FROM steps
WHERE growth <> amount
ORDER BY month, kind, category;
