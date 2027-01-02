-- The same as in 0044, but a statement covers only the alerts of its own card,
-- so the spending on a second card of the same bank is counted too. The cards
-- are kept apart when ledger.account_numbers lists them.
CREATE OR REPLACE VIEW analytics.v_card_spends AS
WITH periods AS MATERIALIZED (
    SELECT institution_code, account_id, first_day, last_day
    FROM ledger.v_statement_periods
    WHERE statement_type = 'credit_card'
), numbers AS MATERIALIZED (
    SELECT institution_code, account_reference, account_id
    FROM ledger.v_account_references
), rows AS (
    SELECT s.institution_code, a.account_id, s.transaction_date, s.direction,
           s.amount, s.currency, true AS is_final
    FROM source.source_tracker AS s
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    LEFT JOIN numbers AS a
           ON a.institution_code = s.institution_code
          AND a.account_reference = coalesce(s.account_reference, '')
    WHERE b.status = 'COMPLETED' AND s.statement_type = 'credit_card'
    UNION ALL
    SELECT n.institution_code, a.account_id, n.transaction_date, n.direction,
           n.amount, n.currency, false
    FROM source.transaction_notifications AS n
    LEFT JOIN numbers AS a
           ON a.institution_code = n.institution_code
          AND a.account_reference = coalesce(n.account_reference, '')
    WHERE n.statement_type = 'credit_card'
      AND NOT EXISTS (
          SELECT 1 FROM periods AS p
          WHERE p.institution_code = n.institution_code
            AND (p.account_id = a.account_id) IS NOT FALSE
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
       count(*) FILTER (WHERE direction = 'debit') AS purchases,
       account_id
FROM rows
GROUP BY institution_code, 2, 3, account_id
ORDER BY month DESC, institution_code, account_id;
