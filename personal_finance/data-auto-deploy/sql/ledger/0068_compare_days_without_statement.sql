-- The same as in 0066, and the printed balance is also compared with the alerts
-- of days that no statement covers. They are the only rows of those days, so
-- without them a later statement could never agree with the ledger.
CREATE OR REPLACE VIEW ledger.v_account_balances AS
WITH changes AS (
    SELECT a.account_id, t.is_final, t.match_state,
           coalesce(b.statement_period_end, t.transaction_date) AS printed_by,
           CASE WHEN (t.direction = 'credit') = (a.kind = 'bank')
                THEN t.amount ELSE -t.amount END AS change
    FROM ledger.accounts AS a
    JOIN ledger.v_transactions AS t USING (account_id)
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
                   WHERE (c.is_final OR c.match_state = 'unmatched')
                     AND c.printed_by <= p.as_of
               ), 0
           ) AS balance_when_printed
    FROM ledger.accounts AS a
    LEFT JOIN ledger.v_bank_balances AS p USING (account_id)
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
LEFT JOIN ledger.v_bank_balances AS p USING (account_id)
ORDER BY a.kind, a.name;

-- The same as in 0066, but a transfer that a person confirmed is not shown for
-- its missing other side.
CREATE OR REPLACE VIEW ledger.v_checks AS
WITH used_accounts AS (
    SELECT DISTINCT institution_code, account_id FROM ledger.v_transactions
    WHERE institution_code <> 'cash'
), linked AS (
    SELECT transaction_id FROM ledger.links WHERE status <> 'rejected'
    UNION
    SELECT other_transaction_id FROM ledger.links
    WHERE status <> 'rejected' AND other_transaction_id IS NOT NULL
), own_accounts AS (
    SELECT institution_code, count(*) AS accounts FROM ledger.accounts
    WHERE institution_code IS NOT NULL GROUP BY institution_code
), numbers AS (
    SELECT institution_code, last_digits, bool_and(is_listed) AS is_listed,
           bool_or(fits_several) AS fits_several
    FROM ledger.v_account_references
    WHERE last_seen >= DATE '2025-04-01'
    GROUP BY institution_code, last_digits
), printed_numbers AS (
    SELECT n.institution_code, count(n.last_digits) AS printed,
           count(n.last_digits) FILTER (
               WHERE NOT n.is_listed AND NOT n.fits_several
           ) AS not_listed,
           count(n.last_digits) FILTER (WHERE n.fits_several) AS unclear
    FROM numbers AS n
    -- An alert can print fewer digits of a number that is here already.
    WHERE n.fits_several OR NOT EXISTS (
        SELECT 1 FROM numbers AS l
        WHERE l.institution_code = n.institution_code
          AND length(l.last_digits) > length(n.last_digits)
          AND right(l.last_digits, length(n.last_digits)) = n.last_digits
    )
    GROUP BY n.institution_code
)
SELECT 'account balance' AS check_name,
       u.institution_code || CASE WHEN o.accounts > 1
           THEN ', ' || coalesce(a.name, 'unknown account') ELSE '' END
           AS item,
       CASE WHEN b.difference IS NULL THEN 'NOT CHECKED'
            WHEN b.difference = 0 THEN 'OK' ELSE 'LOOK' END AS result,
       CASE WHEN a.account_id IS NULL AND o.accounts > 1
                THEN 'add its number to ledger.account_numbers'
            WHEN a.account_id IS NULL THEN 'add it to ledger.accounts'
            WHEN a.opening_balance IS NULL THEN 'its opening balance is empty'
            WHEN b.difference IS NULL THEN 'no balance is printed after it'
            ELSE 'the ledger against the printed balance' END AS finding,
       b.printed_on AS checked_on, b.difference
FROM used_accounts AS u
LEFT JOIN own_accounts AS o USING (institution_code)
LEFT JOIN ledger.accounts AS a USING (account_id)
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
  AND t.decided_by IS DISTINCT FROM 'person'
  AND NOT EXISTS (
      SELECT 1 FROM linked AS l WHERE l.transaction_id = t.transaction_id
  )
UNION ALL
-- A second number can be a second account, an add-on card or a replaced card.
-- Only a person knows, and until then its rows belong to the whole bank.
SELECT 'account number', p.institution_code,
       CASE WHEN p.printed = 0 THEN 'NOT CHECKED'
            WHEN p.not_listed > 0 AND (p.printed > 1 OR o.accounts > 1)
                THEN 'LOOK'
            WHEN p.unclear > 0 THEN 'LOOK'
            ELSE 'OK' END,
       CASE WHEN p.printed = 0 THEN 'no number is printed'
            WHEN p.not_listed > 0 AND (p.printed > 1 OR o.accounts > 1)
                THEN 'list every number in ledger.account_numbers'
            WHEN p.unclear > 0 THEN 'a short number fits several accounts'
            ELSE 'the numbers that are printed' END,
       NULL::date, NULL::numeric
FROM printed_numbers AS p
LEFT JOIN own_accounts AS o USING (institution_code);

-- The job reads the account of each new row. A person lists the numbers.
GRANT SELECT ON ledger.v_account_references TO ledger_writer;
