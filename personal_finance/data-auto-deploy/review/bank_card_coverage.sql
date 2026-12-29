-- Run after 0014. Four read-only results for bank accounts and credit cards.
-- They contain no account numbers or amounts. Accounts are numbered for each
-- reader, from the oldest first transaction.
SELECT CASE WHEN b.s3_key LIKE '%/bank/%' THEN 'bank'
            WHEN b.s3_key LIKE '%/creditcards/%' THEN 'card'
            ELSE 'other' END AS folder,
       coalesce(b.institution_code, original.institution_code, 'not read') AS reader,
       b.status, b.error_code, count(*) AS documents
FROM source.bookkeeper_tracker AS b
LEFT JOIN source.bookkeeper_tracker AS original
       ON b.duplicate_of = original.statement_uuid
WHERE b.document_type = 'STATEMENT'
  AND (coalesce(b.statement_type, original.statement_type)
           IN ('bank_account', 'credit_card')
       OR b.s3_key LIKE '%/bank/%' OR b.s3_key LIKE '%/creditcards/%')
GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4;

-- The first and last day held for each account, and how long ago the last day
-- was. A card that was replaced shows as two accounts.
WITH statements AS (
    SELECT b.statement_uuid, t.institution_code AS reader,
           right(regexp_replace(t.account_reference, '\W', '', 'g'), 4) AS suffix,
           coalesce(b.statement_period_start, min(t.transaction_date)) AS first_day,
           coalesce(b.statement_period_end, max(t.transaction_date)) AS last_day,
           b.statement_period_start IS NOT NULL AS printed_period
    FROM source.bookkeeper_tracker AS b
    JOIN source.source_tracker AS t USING (statement_uuid)
    WHERE b.status = 'COMPLETED'
      AND t.statement_type IN ('bank_account', 'credit_card')
    GROUP BY b.statement_uuid, t.institution_code, 3
)
SELECT reader,
       row_number() OVER (PARTITION BY reader ORDER BY min(first_day), suffix)
           AS account,
       count(*) AS statements,
       count(*) FILTER (WHERE NOT printed_period) AS without_period,
       min(first_day) AS first_day, max(last_day) AS last_day,
       current_date - max(last_day) AS days_since
FROM statements
GROUP BY reader, suffix ORDER BY reader, account;

-- Days between two statements of one account that no statement covers.
-- HDFC and ICICI cards do not store their period, so their transaction dates
-- are used. For them, only a gap of 28 days or more is listed, and it can also
-- be a month in which the card was not used. A late transaction with an old date
-- can hide a gap, so compare the number of statements above with the months.
WITH statements AS (
    SELECT b.statement_uuid, t.institution_code AS reader,
           right(regexp_replace(t.account_reference, '\W', '', 'g'), 4) AS suffix,
           coalesce(b.statement_period_start, min(t.transaction_date)) AS first_day,
           coalesce(b.statement_period_end, max(t.transaction_date)) AS last_day,
           b.statement_period_start IS NOT NULL AS printed_period
    FROM source.bookkeeper_tracker AS b
    JOIN source.source_tracker AS t USING (statement_uuid)
    WHERE b.status = 'COMPLETED'
      AND t.statement_type IN ('bank_account', 'credit_card')
    GROUP BY b.statement_uuid, t.institution_code, 3
), accounts AS (
    SELECT reader, suffix,
           row_number() OVER (PARTITION BY reader ORDER BY min(first_day), suffix)
               AS account
    FROM statements GROUP BY reader, suffix
), ordered AS (
    SELECT a.reader, a.account, s.first_day, s.printed_period,
           max(s.last_day) OVER earlier AS covered_to,
           bool_and(s.printed_period) OVER earlier AS earlier_printed
    FROM statements AS s
    JOIN accounts AS a
      ON a.reader = s.reader AND a.suffix IS NOT DISTINCT FROM s.suffix
    WINDOW earlier AS (
        PARTITION BY a.reader, a.account
        ORDER BY s.first_day, s.last_day, s.statement_uuid
        ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
)
SELECT reader, account, covered_to + 1 AS missing_from,
       first_day - 1 AS missing_to, first_day - covered_to - 1 AS days,
       CASE WHEN printed_period AND earlier_printed THEN 'missing'
            ELSE 'missing or not used' END AS finding
FROM ordered
WHERE first_day - covered_to - 1
      >= CASE WHEN printed_period AND earlier_printed THEN 1 ELSE 28 END
ORDER BY reader, account, missing_from;

-- Statements without transactions. They name no account, so the result above
-- cannot use them. One of these can explain a gap.
SELECT b.institution_code AS reader, b.statement_period_start AS first_day,
       b.statement_period_end AS last_day, count(*) AS statements
FROM source.bookkeeper_tracker AS b
WHERE b.status = 'COMPLETED'
  AND b.statement_type IN ('bank_account', 'credit_card')
  AND NOT EXISTS (SELECT 1 FROM source.source_tracker AS t
                  WHERE t.statement_uuid = b.statement_uuid)
GROUP BY 1, 2, 3 ORDER BY 1, 2;
