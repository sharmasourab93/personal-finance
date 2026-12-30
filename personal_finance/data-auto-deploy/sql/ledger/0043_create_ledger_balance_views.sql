-- The balance of each account from its transactions, next to the printed one.
-- For a card it is what is owed. Alerts without a statement stay apart, and
-- alerts that need review are not counted.
CREATE VIEW ledger.v_account_balances AS
WITH changes AS (
    SELECT a.account_id, t.transaction_date, t.is_final, t.match_state,
           CASE WHEN (t.direction = 'credit') = (a.kind = 'bank')
                THEN t.amount ELSE -t.amount END AS change
    FROM ledger.accounts AS a
    JOIN ledger.v_transactions AS t USING (institution_code)
    WHERE t.transaction_date >= a.opening_date
    UNION ALL
    -- An account without statements changes by the other side of a transfer.
    SELECT a.account_id, t.transaction_date, t.is_final, t.match_state,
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
                   WHERE c.is_final AND c.transaction_date <= p.as_of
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

-- What is still owed. Only confirmed links count.
CREATE VIEW ledger.v_dues AS
WITH totals AS (
    SELECT d.due_id,
           CASE WHEN d.status = 'written off' THEN 0 ELSE
               d.opening_balance + coalesce(sum(
                   CASE WHEN (t.direction = 'debit')
                             = (d.kind IN ('lent', 'deposit paid'))
                        THEN l.amount ELSE -l.amount END
               ) FILTER (WHERE l.status = 'confirmed'), 0)
           END AS owed,
           max(t.transaction_date) FILTER (WHERE l.status = 'confirmed')
               AS last_payment,
           count(*) FILTER (WHERE l.status = 'suggested') AS links_to_confirm
    FROM ledger.dues AS d
    LEFT JOIN ledger.links AS l USING (due_id)
    LEFT JOIN ledger.transactions AS t USING (transaction_id)
    GROUP BY d.due_id
)
SELECT d.due_id, d.name, d.kind, d.status,
       CASE WHEN d.kind IN ('lent', 'deposit paid') THEN t.owed END
           AS owed_to_me,
       CASE WHEN d.kind IN ('borrowed', 'loan') THEN t.owed END AS owed_by_me,
       t.last_payment, t.links_to_confirm
FROM ledger.dues AS d
JOIN totals AS t USING (due_id)
ORDER BY d.status = 'pending' DESC, d.kind, d.name;

-- The payments behind each amount in v_dues, with the bank, card or cash row
-- that each one came from.
CREATE VIEW ledger.v_due_payments AS
SELECT d.due_id, d.name, d.kind, t.transaction_date,
       CASE WHEN t.direction = 'debit' THEN 'paid' ELSE 'received' END
           AS payment,
       l.amount, t.institution_code, t.statement_type, t.description,
       l.status AS link_status, l.link_id, t.transaction_id,
       t.source_record_id, t.notification_id, t.cash_id
FROM ledger.links AS l
JOIN ledger.dues AS d USING (due_id)
JOIN ledger.v_transactions AS t USING (transaction_id)
WHERE l.status <> 'rejected'
ORDER BY d.name, t.transaction_date, l.link_id;
