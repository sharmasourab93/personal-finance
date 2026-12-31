-- The same as in 0047, and an alert that is marked as a suspected duplicate
-- waits for review. Before, it counted until its statement arrived, so one
-- payment with two alerts was counted twice.
CREATE OR REPLACE VIEW ledger.v_transactions AS
WITH periods AS (
    -- Some card readers store no period, so use the dates of the rows.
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
    WHERE b.status = 'COMPLETED'
      AND b.statement_type IN ('bank_account', 'credit_card')
)
SELECT t.transaction_id, t.part_no, t.transaction_date,
       coalesce(s.institution_code, n.institution_code, 'cash')
           AS institution_code,
       coalesce(s.statement_type, n.statement_type, 'cash') AS statement_type,
       t.direction, t.amount, t.currency, t.description,
       c.type, c.category, c.sub_category,
       t.status, t.decided_by, t.reason, t.note,
       CASE
           WHEN t.cash_id IS NOT NULL THEN 'cash'
           WHEN num_nulls(t.source_record_id, t.notification_id) = 0
               THEN 'matched'
           WHEN t.source_record_id IS NOT NULL THEN 'statement only'
           WHEN EXISTS (
               SELECT 1 FROM periods AS p
               WHERE p.institution_code = n.institution_code
                 AND t.transaction_date BETWEEN p.first_day AND p.last_day
           ) THEN 'review'
           -- The bank sent two alerts for one payment. The job marks one of
           -- them, and a person can set that mark to ignored.
           WHEN EXISTS (
               SELECT 1 FROM ledger.open_records AS o
               WHERE o.source_table = 'transaction_notifications'
                 AND o.source_key = t.notification_id::text
                 AND o.stage = 'add_rows'
                 AND o.reason_code = 'suspected_duplicate'
                 AND o.state = 'waiting'
           ) THEN 'review'
           ELSE 'unmatched'
       END AS match_state,
       num_nonnulls(t.source_record_id, t.cash_id) > 0 AS is_final,
       t.source_record_id, t.notification_id, t.cash_id, t.rule_id
FROM ledger.transactions AS t
LEFT JOIN source.source_tracker AS s
       ON s.source_record_id = t.source_record_id
LEFT JOIN source.transaction_notifications AS n
       ON n.notification_id = t.notification_id
LEFT JOIN ledger.categories AS c ON c.category_id = t.category_id
WHERE t.replaced_by IS NULL;
