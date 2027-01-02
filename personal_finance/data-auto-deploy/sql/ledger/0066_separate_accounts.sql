-- One bank can hold several accounts or cards of the same kind. Until now a row
-- belonged to its bank only, so a statement of one card also covered the alerts
-- of another card.
--
-- A bank with one account needs nothing new: every row belongs to it. For a
-- second account, add it to ledger.accounts and list the numbers of both in
-- ledger.account_numbers.
ALTER TABLE ledger.accounts
    DROP CONSTRAINT accounts_institution_code_key,
    ADD CONSTRAINT accounts_account_and_institution_key
        UNIQUE (account_id, institution_code);

-- The numbers that the documents print for an account. One account can have
-- several, such as an add-on card or a card that was replaced. The real rows are
-- private and are never added to this repository.
CREATE TABLE ledger.account_numbers (
    institution_code text NOT NULL,
    last_digits text NOT NULL CHECK (last_digits ~ '^[0-9]{4}$'),
    account_id integer NOT NULL,
    note text,
    PRIMARY KEY (institution_code, last_digits),
    FOREIGN KEY (account_id, institution_code)
        REFERENCES ledger.accounts (account_id, institution_code)
);

-- The own account behind each printed number. It is empty when that is not
-- certain, and is never guessed. An empty account_reference means that the
-- document prints no number.
CREATE VIEW ledger.v_account_references AS
WITH printed AS (
    SELECT institution_code, coalesce(account_reference, '')
               AS account_reference, transaction_date
    FROM source.source_tracker
    WHERE statement_type IN ('bank_account', 'credit_card')
    UNION ALL
    SELECT institution_code, coalesce(account_reference, ''), transaction_date
    FROM source.transaction_notifications
), numbers AS (
    SELECT institution_code, account_reference,
           -- Only the digits at the end, because the middle can be masked.
           right(substring(
               regexp_replace(account_reference, '\W', '', 'g') FROM '[0-9]+$'
           ), 4) AS last_digits,
           max(transaction_date) AS last_seen
    FROM printed
    GROUP BY institution_code, account_reference
), only_account AS (
    SELECT institution_code, min(account_id) AS account_id
    FROM ledger.accounts
    WHERE institution_code IS NOT NULL
    GROUP BY institution_code HAVING count(*) = 1
)
SELECT n.institution_code, n.account_reference, n.last_digits, n.last_seen,
       coalesce(l.account_id, o.account_id) AS account_id,
       l.account_id IS NOT NULL AS is_listed,
       l.accounts > 1 AS fits_several
FROM numbers AS n
LEFT JOIN only_account AS o USING (institution_code)
CROSS JOIN LATERAL (
    -- Some alerts print fewer than four digits. They count when they fit only
    -- one account.
    SELECT count(DISTINCT a.account_id) AS accounts,
           CASE WHEN count(DISTINCT a.account_id) = 1
                THEN min(a.account_id) END AS account_id
    FROM ledger.account_numbers AS a
    WHERE a.institution_code = n.institution_code
      AND length(n.last_digits) >= 2
      AND right(a.last_digits, length(n.last_digits)) = n.last_digits
) AS l;

-- The days that each bank or card statement covers, and its account. A statement
-- without rows names no account. When its bank has several, it is left out, so
-- that it never hides the alerts of another account.
CREATE VIEW ledger.v_statement_periods AS
WITH rows AS (
    SELECT s.statement_uuid,
           min(s.transaction_date) AS first_day,
           max(s.transaction_date) AS last_day,
           -- A statement can list add-on cards that nobody has named yet.
           CASE WHEN count(DISTINCT r.account_id) = 1
                THEN min(r.account_id) END AS account_id
    FROM source.source_tracker AS s
    LEFT JOIN ledger.v_account_references AS r
           ON r.institution_code = s.institution_code
          AND r.account_reference = coalesce(s.account_reference, '')
    GROUP BY s.statement_uuid
)
SELECT b.statement_uuid, b.institution_code, b.statement_type,
       CASE WHEN r.statement_uuid IS NOT NULL THEN r.account_id ELSE (
           -- No rows, so no number. Only a single account is certain.
           SELECT min(a.account_id) FROM ledger.accounts AS a
           WHERE a.institution_code = b.institution_code
           HAVING count(*) = 1
       ) END AS account_id,
       -- Some card readers store no period, so use the dates of the rows.
       coalesce(b.statement_period_start, r.first_day) AS first_day,
       coalesce(b.statement_period_end, r.last_day) AS last_day
FROM source.bookkeeper_tracker AS b
LEFT JOIN rows AS r USING (statement_uuid)
WHERE b.status = 'COMPLETED'
  AND b.statement_type IN ('bank_account', 'credit_card')
  AND (r.statement_uuid IS NOT NULL OR (
      SELECT count(*) FROM ledger.accounts AS a
      WHERE a.institution_code = b.institution_code
  ) <= 1);

-- The same as in 0060, and a statement covers only the alerts of its own
-- account. When either account is unknown, it still covers them.
CREATE OR REPLACE VIEW ledger.v_transactions AS
WITH periods AS MATERIALIZED (
    SELECT institution_code, account_id, first_day, last_day
    FROM ledger.v_statement_periods
), numbers AS MATERIALIZED (
    SELECT institution_code, account_reference, account_id
    FROM ledger.v_account_references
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
                 AND (p.account_id = an.account_id) IS NOT FALSE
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
       t.source_record_id, t.notification_id, t.cash_id, t.rule_id,
       coalesce(sn.account_id, an.account_id) AS account_id
FROM ledger.transactions AS t
LEFT JOIN source.source_tracker AS s
       ON s.source_record_id = t.source_record_id
LEFT JOIN numbers AS sn
       ON sn.institution_code = s.institution_code
      AND sn.account_reference = coalesce(s.account_reference, '')
LEFT JOIN source.transaction_notifications AS n
       ON n.notification_id = t.notification_id
LEFT JOIN numbers AS an
       ON an.institution_code = n.institution_code
      AND an.account_reference = coalesce(n.account_reference, '')
LEFT JOIN ledger.categories AS c ON c.category_id = t.category_id
WHERE t.replaced_by IS NULL;

-- The same as in 0058, with the last balance of each account.
CREATE OR REPLACE VIEW ledger.v_bank_balances AS
SELECT DISTINCT ON (b.institution_code, p.account_id)
       b.institution_code,
       CASE WHEN b.statement_type = 'bank_account'
            THEN (b.statement_metadata ->> 'closing_balance')::numeric
            ELSE (b.statement_metadata -> 'summary'
                  ->> 'closing_balance')::numeric
                 - coalesce((b.statement_metadata -> 'summary'
                             ->> 'due_rounding_adjustment')::numeric, 0)
       END AS balance,
       p.last_day AS as_of,
       p.account_id
FROM source.bookkeeper_tracker AS b
JOIN ledger.v_statement_periods AS p USING (statement_uuid)
WHERE CASE b.statement_type
          WHEN 'bank_account'
              THEN b.statement_metadata ->> 'closing_balance'
          WHEN 'credit_card'
              THEN b.statement_metadata -> 'summary' ->> 'closing_balance'
      END IS NOT NULL
  AND p.last_day IS NOT NULL
ORDER BY b.institution_code, p.account_id, as_of DESC, b.completed_at DESC;

-- The same as in 0058, but joined by the account and not by its bank.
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
                   WHERE c.is_final AND c.printed_by <= p.as_of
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

-- The same as in 0058, with one line for each account of a bank, and a check
-- of the numbers that the documents print.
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
