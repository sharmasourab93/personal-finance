-- Start here. One readable line for each transaction.
--   matched         an alert and its statement row
--   statement only  there was no alert
--   unmatched       an alert that waits for its statement
--   review          an alert that its statement does not show
--   cash            typed by hand
CREATE VIEW ledger.v_transactions AS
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
           ELSE 'unmatched'
       END AS match_state,
       num_nonnulls(t.source_record_id, t.cash_id) > 0 AS is_final,
       t.source_record_id, t.notification_id, t.cash_id, t.rule_id
FROM ledger.transactions AS t
LEFT JOIN source.source_tracker AS s
       ON s.source_record_id = t.source_record_id
LEFT JOIN source.transaction_notifications AS n
       ON n.notification_id = t.notification_id
LEFT JOIN ledger.categories AS c ON c.category_id = t.category_id;

-- Cash in hand after each row. It starts at the count, so rows before that day
-- show nothing, and so does every row until cash is counted.
CREATE VIEW ledger.v_cash AS
SELECT c.cash_id, c.transaction_date, c.kind, c.description,
       CASE WHEN c.direction = 'credit' THEN c.amount END AS money_in,
       CASE WHEN c.direction = 'debit' THEN c.amount END AS money_out,
       CASE WHEN c.transaction_date >= s.transaction_date THEN
           sum(CASE WHEN c.direction = 'credit' THEN c.amount
                    ELSE -c.amount END)
               FILTER (WHERE c.transaction_date >= s.transaction_date)
               OVER (ORDER BY c.transaction_date, c.kind <> 'counted',
                              c.direction, c.cash_id)
       END AS cash_in_hand,
       c.note
FROM ledger.cash_transactions AS c
LEFT JOIN ledger.cash_transactions AS s ON s.kind = 'counted'
ORDER BY c.transaction_date, c.kind <> 'counted', c.direction, c.cash_id;

-- Every description seen so far, most frequent first. New rules come from here.
CREATE VIEW ledger.v_descriptions AS
WITH rows AS (
    SELECT s.description, s.statement_type, s.direction, s.transaction_date
    FROM source.source_tracker AS s
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE b.status = 'COMPLETED'
      AND s.statement_type IN ('bank_account', 'credit_card')
    UNION ALL
    SELECT description, 'cash', direction, transaction_date
    FROM ledger.cash_transactions
    WHERE kind IN ('spent', 'received')
)
SELECT upper(regexp_replace(description, '[^A-Za-z]', '', 'g')) AS letters,
       statement_type, direction,
       count(*) AS seen,
       min(transaction_date) AS first_seen,
       max(transaction_date) AS last_seen,
       min(description) AS example
FROM rows
GROUP BY 1, 2, 3
ORDER BY seen DESC, letters;
