-- The same as in 0037, with the cards that print what is owed. For a card, the
-- rounding of the printed amount is taken out, so that it can be compared.
CREATE OR REPLACE VIEW ledger.v_bank_balances AS
SELECT DISTINCT ON (b.institution_code)
       b.institution_code,
       CASE WHEN b.statement_type = 'bank_account'
            THEN (b.statement_metadata ->> 'closing_balance')::numeric
            ELSE (b.statement_metadata -> 'summary'
                  ->> 'closing_balance')::numeric
                 - coalesce((b.statement_metadata -> 'summary'
                             ->> 'due_rounding_adjustment')::numeric, 0)
       END AS balance,
       coalesce(b.statement_period_end, r.last_day) AS as_of
FROM source.bookkeeper_tracker AS b
-- Some readers store no period, so use the date of the last row.
LEFT JOIN LATERAL (
    SELECT max(s.transaction_date) AS last_day
    FROM source.source_tracker AS s
    WHERE s.statement_uuid = b.statement_uuid
) AS r ON true
WHERE b.status = 'COMPLETED'
  AND CASE b.statement_type
          WHEN 'bank_account'
              THEN b.statement_metadata ->> 'closing_balance'
          WHEN 'credit_card'
              THEN b.statement_metadata -> 'summary' ->> 'closing_balance'
      END IS NOT NULL
  AND coalesce(b.statement_period_end, r.last_day) IS NOT NULL
ORDER BY b.institution_code, as_of DESC, b.completed_at DESC;

-- The same as in 0043, but a row belongs to the statement that prints it. A bank
-- can date the interest of a month on the first day of the next one.
CREATE OR REPLACE VIEW ledger.v_account_balances AS
WITH changes AS (
    SELECT a.account_id, t.is_final, t.match_state,
           coalesce(b.statement_period_end, t.transaction_date) AS printed_by,
           CASE WHEN (t.direction = 'credit') = (a.kind = 'bank')
                THEN t.amount ELSE -t.amount END AS change
    FROM ledger.accounts AS a
    JOIN ledger.v_transactions AS t USING (institution_code)
    LEFT JOIN source.source_tracker AS s USING (source_record_id)
    LEFT JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE t.transaction_date >= a.opening_date
    UNION ALL
    -- An account without statements changes by the other side of a transfer.
    SELECT a.account_id, t.is_final, t.match_state, t.transaction_date,
           CASE WHEN (t.direction = 'debit') = (a.kind = 'bank')
                THEN l.amount ELSE -l.amount END
    FROM ledger.accounts AS a
    JOIN ledger.links AS l USING (account_id)
    JOIN ledger.v_transactions AS t USING (transaction_id)
    WHERE l.status = 'confirmed' AND t.transaction_date >= a.opening_date
), totals AS (
    SELECT a.account_id,
           a.opening_balance
           + coalesce(sum(c.change) FILTER (WHERE c.is_final), 0) AS balance,
           coalesce(
               sum(c.change) FILTER (WHERE c.match_state = 'unmatched'), 0
           ) AS change_in_alerts,
           a.opening_balance + coalesce(
               sum(c.change) FILTER (
                   WHERE c.is_final AND c.printed_by <= p.as_of
               ), 0
           ) AS balance_when_printed
    FROM ledger.accounts AS a
    LEFT JOIN ledger.v_bank_balances AS p USING (institution_code)
    LEFT JOIN changes AS c USING (account_id)
    GROUP BY a.account_id
)
SELECT a.account_id, a.name, a.kind, t.balance, t.change_in_alerts,
       p.balance AS printed_balance, p.as_of AS printed_on,
       -- Anything but zero is a missing or repeated row.
       CASE WHEN p.as_of >= a.opening_date
            THEN t.balance_when_printed - p.balance END AS difference
FROM ledger.accounts AS a
JOIN totals AS t USING (account_id)
LEFT JOIN ledger.v_bank_balances AS p USING (institution_code)
ORDER BY a.kind, a.name;

-- What must always be true in the ledger. One row for each thing that was
-- checked. A check that has nothing to compare says NOT CHECKED, so that it
-- never looks like a good result.
CREATE VIEW ledger.v_checks AS
WITH used_accounts AS (
    SELECT DISTINCT institution_code FROM ledger.v_transactions
    WHERE institution_code <> 'cash'
), linked AS (
    SELECT transaction_id FROM ledger.links WHERE status <> 'rejected'
    UNION
    SELECT other_transaction_id FROM ledger.links
    WHERE status <> 'rejected' AND other_transaction_id IS NOT NULL
)
SELECT 'account balance' AS check_name, u.institution_code AS item,
       CASE WHEN b.difference IS NULL THEN 'NOT CHECKED'
            WHEN b.difference = 0 THEN 'OK' ELSE 'LOOK' END AS result,
       CASE WHEN a.account_id IS NULL THEN 'add it to ledger.accounts'
            WHEN a.opening_balance IS NULL THEN 'its opening balance is empty'
            WHEN b.difference IS NULL THEN 'no balance is printed after it'
            ELSE 'the ledger against the printed balance' END AS finding,
       b.printed_on AS checked_on, b.difference
FROM used_accounts AS u
LEFT JOIN ledger.accounts AS a USING (institution_code)
LEFT JOIN ledger.v_account_balances AS b USING (account_id)
UNION ALL
SELECT 'cash in hand', 'cash',
       CASE WHEN min(c.cash_in_hand) IS NULL THEN 'NOT CHECKED'
            WHEN min(c.cash_in_hand) < 0 THEN 'LOOK' ELSE 'OK' END,
       CASE WHEN min(c.cash_in_hand) IS NULL THEN 'type what was counted'
            ELSE 'the lowest cash in hand' END,
       max(c.transaction_date), min(c.cash_in_hand)
FROM ledger.v_cash AS c
UNION ALL
SELECT 'money owed', d.name,
       CASE WHEN o.owed < 0 OR (d.status = 'closed' AND o.owed <> 0)
            THEN 'LOOK' ELSE 'OK' END,
       CASE WHEN o.owed < 0 THEN 'more came back than was owed'
            WHEN d.status = 'closed' AND o.owed <> 0
                THEN 'closed, but not zero'
            ELSE 'what is still owed' END,
       d.last_payment, o.owed
FROM ledger.v_dues AS d
CROSS JOIN LATERAL (
    SELECT coalesce(d.owed_to_me, d.owed_by_me) AS owed
) AS o
UNION ALL
SELECT 'loan schedule', p.loan || ', instalment ' || p.instalment,
       CASE WHEN p.balance_difference IS NULL THEN 'NOT CHECKED'
            -- The bank rounds the last instalment.
            WHEN abs(p.balance_difference) < 1 THEN 'OK' ELSE 'LOOK' END,
       'the balance after this instalment', p.payment_month,
       p.balance_difference
FROM source.v_loan_payments AS p
WHERE p.payment_month >= DATE '2025-04-01'
UNION ALL
-- A transfer that only a rule recognised. Its other side was not found.
SELECT 'both sides of a transfer', t.transaction_id::text, 'LOOK',
       t.sub_category || ' without its other side', t.transaction_date,
       t.amount
FROM ledger.v_transactions AS t
WHERE t.type = 'self transfer' AND t.is_final
  AND NOT EXISTS (
      SELECT 1 FROM linked AS l WHERE l.transaction_id = t.transaction_id
  );

GRANT SELECT ON ledger.v_checks TO ledger_writer;
