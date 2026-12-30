-- These two views read only the source schema, so they work before anything
-- fills the ledger.

-- The balance that each bank printed last, and the day it is for.
CREATE VIEW ledger.v_bank_balances AS
SELECT DISTINCT ON (b.institution_code)
       b.institution_code,
       (b.statement_metadata ->> 'closing_balance')::numeric AS balance,
       coalesce(b.statement_period_end, r.last_day) AS as_of
FROM source.bookkeeper_tracker AS b
-- Some readers store no period, so use the date of the last row.
LEFT JOIN LATERAL (
    SELECT max(s.transaction_date) AS last_day
    FROM source.source_tracker AS s
    WHERE s.statement_uuid = b.statement_uuid
) AS r ON true
WHERE b.status = 'COMPLETED'
  AND b.statement_type = 'bank_account'
  AND b.statement_metadata ->> 'closing_balance' IS NOT NULL
  AND coalesce(b.statement_period_end, r.last_day) IS NOT NULL
ORDER BY b.institution_code, as_of DESC, b.completed_at DESC;

-- What was spent on each card in each month, with fees and interest. Alerts
-- count only on days that no statement of the card covers yet, and stay apart.
CREATE VIEW ledger.v_card_spends AS
WITH periods AS (
    SELECT b.institution_code,
           coalesce(b.statement_period_start, r.first_day) AS first_day,
           coalesce(b.statement_period_end, r.last_day) AS last_day
    FROM source.bookkeeper_tracker AS b
    LEFT JOIN LATERAL (
        SELECT min(s.transaction_date) AS first_day,
               max(s.transaction_date) AS last_day
        FROM source.source_tracker AS s
        WHERE s.statement_uuid = b.statement_uuid
    ) AS r ON true
    WHERE b.status = 'COMPLETED' AND b.statement_type = 'credit_card'
), rows AS (
    SELECT s.institution_code, s.transaction_date, s.direction, s.amount,
           s.currency, true AS is_final
    FROM source.source_tracker AS s
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE b.status = 'COMPLETED' AND s.statement_type = 'credit_card'
    UNION ALL
    SELECT n.institution_code, n.transaction_date, n.direction, n.amount,
           n.currency, false
    FROM source.transaction_notifications AS n
    WHERE n.statement_type = 'credit_card'
      AND NOT EXISTS (
          SELECT 1 FROM periods AS p
          WHERE p.institution_code = n.institution_code
            AND n.transaction_date BETWEEN p.first_day AND p.last_day
      )
)
SELECT institution_code,
       date_trunc('month', transaction_date)::date AS month,
       currency,
       coalesce(sum(amount) FILTER (WHERE is_final AND direction = 'debit'), 0)
           AS spent,
       coalesce(
           sum(amount) FILTER (WHERE NOT is_final AND direction = 'debit'), 0
       ) AS spent_in_alerts,
       -- Bill payments, refunds and cashback together.
       coalesce(
           sum(amount) FILTER (WHERE is_final AND direction = 'credit'), 0
       ) AS paid_or_refunded,
       count(*) FILTER (WHERE direction = 'debit') AS purchases
FROM rows
GROUP BY 1, 2, 3
ORDER BY month DESC, institution_code;
