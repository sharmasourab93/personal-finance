-- Checks on the source tables, from 1 April 2025. They only read the source
-- schema. Files in this folder can be edited and deployed again.
--
-- Start with v_source_checks. It has one line for each check and account, and
-- shows no amounts. v_findings has the private details of every line.
DROP VIEW IF EXISTS quality.v_source_checks;
DROP VIEW IF EXISTS quality.v_findings;
DROP VIEW IF EXISTS quality.v_statements;

-- Typed by hand, for statements that do not store their own limit. Add a row
-- when the bank changes it. Never add real rows to this repository.
CREATE TABLE IF NOT EXISTS quality.card_limits (
    reader text NOT NULL,
    account_last4 text NOT NULL CHECK (account_last4 ~ '^[0-9]{4}$'),
    valid_from date NOT NULL,
    credit_limit numeric NOT NULL
        CHECK (credit_limit > 0 AND credit_limit < 'Infinity'::numeric),
    PRIMARY KEY (reader, account_last4, valid_from)
);

-- A finding that a person looked at and explained.
CREATE TABLE IF NOT EXISTS quality.accepted_findings (
    check_name text NOT NULL,
    item text NOT NULL,
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    accepted_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (check_name, item)
);

-- One row for each bank or card statement, with its printed balances. For a
-- card, a balance is the amount owed. HDFC and ICICI cards do not store their
-- period, so their transaction dates are used.
CREATE VIEW quality.v_statements AS
WITH facts AS (
    SELECT b.statement_uuid,
           coalesce(b.institution_code, min(t.institution_code)) AS reader,
           coalesce(b.statement_type, min(t.statement_type)) AS kind,
           b.statement_period_start IS NOT NULL
               AND b.statement_period_end IS NOT NULL AS printed_period,
           coalesce(b.statement_period_start, min(t.transaction_date)) AS first_day,
           coalesce(b.statement_period_end, max(t.transaction_date)) AS last_day,
           -- One ICICI statement can hold add-on cards. Use the first card.
           -- A line of zero can name a card that is not in use, so it comes last.
           (array_agg(right(regexp_replace(t.account_reference, '\W', '', 'g'), 4)
                      ORDER BY t.amount = 0, t.source_record_id)
               FILTER (WHERE t.account_reference ~ '\w'))[1] AS printed_last4,
           coalesce(sum(t.amount) FILTER (WHERE t.direction = 'debit'), 0) AS debits,
           coalesce(sum(t.amount) FILTER (WHERE t.direction = 'credit'), 0) AS credits,
           coalesce(b.statement_metadata ->> 'opening_balance',
                    b.statement_metadata -> 'summary' ->> 'opening_balance')::numeric
               AS opening,
           coalesce(b.statement_metadata ->> 'closing_balance',
                    b.statement_metadata -> 'summary' ->> 'closing_balance')::numeric
               AS closing,
           -- Some cards print the amount owed in whole rupees.
           coalesce(b.statement_metadata -> 'summary' ->> 'due_rounding_adjustment',
                    '0')::numeric AS rounding,
           (b.statement_metadata ->> 'credit_limit')::numeric AS credit_limit
    FROM source.bookkeeper_tracker AS b
    LEFT JOIN source.source_tracker AS t USING (statement_uuid)
    WHERE b.status = 'COMPLETED' AND b.document_type = 'STATEMENT'
    GROUP BY b.statement_uuid
), only_account AS (
    SELECT reader, min(printed_last4) AS last4 FROM facts
    GROUP BY reader HAVING count(DISTINCT printed_last4) = 1
), named AS (
    -- A statement without transactions names no account. Place it only when the
    -- reader has a single account.
    SELECT f.*, coalesce(f.printed_last4, o.last4) AS account_last4
    FROM facts AS f LEFT JOIN only_account AS o USING (reader)
    WHERE f.kind IN ('bank_account', 'credit_card')
), accounts AS (
    SELECT reader, account_last4,
           row_number() OVER (PARTITION BY reader
                              ORDER BY min(first_day), account_last4) AS account
    FROM named WHERE account_last4 IS NOT NULL
    GROUP BY reader, account_last4
)
SELECT n.statement_uuid, n.reader, n.kind, a.account, n.account_last4,
       n.printed_period, n.first_day, n.last_day, n.debits, n.credits,
       n.opening, n.closing, n.rounding, n.credit_limit
FROM named AS n LEFT JOIN accounts AS a USING (reader, account_last4);

-- One row for each thing that was checked. This prints private values.
-- Results are OK, LOOK, WAITING for a later statement, NOT CHECKED when a
-- figure is missing, INFO and ACCEPTED.
CREATE VIEW quality.v_findings AS
WITH scope AS (
    SELECT DATE '2025-04-01' AS first_day
), steps AS (
    SELECT s.*,
           lag(s.last_day) OVER w AS prior_last_day,
           lag(s.printed_period) OVER w AS prior_printed,
           lag(s.closing) OVER w AS prior_closing,
           lag(s.rounding) OVER w AS prior_rounding
    FROM quality.v_statements AS s
    WHERE s.account IS NOT NULL AND s.last_day IS NOT NULL
    WINDOW w AS (PARTITION BY s.reader, s.account
                 ORDER BY s.last_day, s.first_day, s.statement_uuid)
), compared AS (
    SELECT p.*,
           -- Unknown when either balance is missing.
           p.opening IN (p.prior_closing, p.prior_closing - p.prior_rounding)
               OR (p.kind = 'credit_card' AND abs(p.opening - p.prior_closing) < 1)
               AS continues,
           p.first_day - p.prior_last_day - 1 AS days_missing
    FROM steps AS p CROSS JOIN scope
    WHERE p.last_day >= scope.first_day
), bank AS (
    SELECT t.source_record_id, t.transaction_date, t.direction, t.amount,
           concat(t.institution_code, '/',
                  right(regexp_replace(t.account_reference, '\W', '', 'g'), 4))
               AS account
    FROM source.source_tracker AS t
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE b.status = 'COMPLETED' AND t.statement_type = 'bank_account'
), bank_end AS (
    SELECT max(last_day) AS last_day FROM quality.v_statements
    WHERE kind = 'bank_account'
), card_credits AS (
    SELECT t.source_record_id, s.reader, s.account, t.transaction_date,
           t.amount, t.description,
           t.description ~* '(payment|received|autopay|auto debit|bbps|bppy|net ?banking|neft|imps|upi)'
               AND t.description !~* '(refund|revers|cash ?back)' AS is_payment
    FROM source.source_tracker AS t
    JOIN quality.v_statements AS s USING (statement_uuid)
    CROSS JOIN scope
    WHERE s.kind = 'credit_card' AND t.direction = 'credit'
      AND t.transaction_date >= scope.first_day
), payments AS (
    -- Two equal payments need two bank rows.
    SELECT c.*,
           (SELECT count(*) FROM card_credits AS o
            WHERE o.is_payment AND o.amount = c.amount
              AND o.transaction_date BETWEEN c.transaction_date - 5
                                         AND c.transaction_date + 5) AS card_rows,
           (SELECT count(*) FROM bank AS b
            WHERE b.direction = 'debit' AND b.amount = c.amount
              AND b.transaction_date BETWEEN c.transaction_date - 5
                                         AND c.transaction_date + 5) AS bank_rows
    FROM card_credits AS c WHERE c.is_payment
), unpaid_days AS (
    SELECT p.transaction_date, sum(p.amount) AS total
    FROM payments AS p WHERE p.bank_rows < p.card_rows
    GROUP BY p.transaction_date
    HAVING count(DISTINCT (p.reader, p.account)) > 1
), paid_together AS (
    -- One bank row can pay several cards on one day, if the sum is exact. That
    -- row must not be needed by another day or by a single payment.
    SELECT u.transaction_date
    FROM unpaid_days AS u
    WHERE (SELECT count(*) FROM bank AS b
           WHERE b.direction = 'debit' AND b.amount = u.total
             AND b.transaction_date BETWEEN u.transaction_date - 5
                                        AND u.transaction_date + 5)
       >= (SELECT count(*) FROM unpaid_days AS o
           WHERE o.total = u.total
             AND o.transaction_date BETWEEN u.transaction_date - 5
                                        AND u.transaction_date + 5)
        + (SELECT count(*) FROM payments AS p
           WHERE p.amount = u.total
             AND p.transaction_date BETWEEN u.transaction_date - 5
                                        AND u.transaction_date + 5)
), slips AS (
    SELECT v.statement_uuid, v.month, v.net_pay,
           (v.month + interval '1 month')::date - 1 AS month_end,
           count(*) OVER (PARTITION BY v.month) AS slips_in_month
    FROM source.v_salary_by_month AS v
), salary_credits AS (
    SELECT s.*, b.account, b.transaction_date
    FROM slips AS s CROSS JOIN scope
    LEFT JOIN bank AS b
           ON b.direction = 'credit' AND b.amount = s.net_pay
          AND b.transaction_date BETWEEN s.month_end - 10 AND s.month_end + 10
    WHERE s.month >= scope.first_day
), salaries AS (
    -- A salary can move on to another account of the same person. Take away one
    -- credit for each such transfer, but always keep the salary itself.
    SELECT c.statement_uuid, c.month, c.net_pay, c.month_end, c.slips_in_month,
           CASE WHEN count(c.account) = 0 THEN 0
                ELSE greatest(1, count(c.account) - (
                    SELECT count(*) FROM bank AS d
                    WHERE d.direction = 'debit' AND d.amount = c.net_pay
                      AND EXISTS (
                          SELECT 1 FROM salary_credits AS later
                          WHERE later.statement_uuid = c.statement_uuid
                            AND later.account <> d.account
                            AND later.transaction_date BETWEEN d.transaction_date
                                                    AND d.transaction_date + 3)
                )) END AS bank_rows
    FROM salary_credits AS c
    GROUP BY c.statement_uuid, c.month, c.net_pay, c.month_end, c.slips_in_month
), found AS (
    SELECT 'balance continues' AS check_name, reader AS source, account,
           statement_uuid::text AS item, first_day AS finding_date,
           CASE WHEN prior_last_day IS NULL THEN 'INFO'
                WHEN continues IS NULL THEN 'NOT CHECKED'
                WHEN continues THEN 'OK' ELSE 'LOOK' END AS result,
           CASE WHEN prior_last_day IS NULL THEN 'first statement'
                WHEN continues IS NULL THEN 'a balance is not stored'
                WHEN continues THEN 'continues'
                WHEN first_day <= prior_last_day THEN 'the two statements overlap'
                ELSE 'a statement is missing or was read wrongly' END AS finding,
           prior_closing AS expected, opening AS actual
    FROM compared
    UNION ALL
    SELECT 'rows add up', reader, account, statement_uuid::text, first_day,
           CASE WHEN opening IS NULL OR closing IS NULL THEN 'NOT CHECKED'
                WHEN closing - rounding = moved THEN 'OK' ELSE 'LOOK' END,
           CASE WHEN opening IS NULL OR closing IS NULL
                THEN 'a balance is not stored'
                ELSE 'printed closing balance against the stored rows' END,
           closing - rounding, moved
    FROM (SELECT c.*, CASE WHEN c.kind = 'bank_account'
                           THEN c.opening - c.debits + c.credits
                           ELSE c.opening + c.debits - c.credits END AS moved
          FROM compared AS c) AS sums
    UNION ALL
    SELECT 'no month missing', c.reader, c.account, c.statement_uuid::text,
           c.first_day,
           CASE WHEN c.prior_last_day IS NULL THEN
                    CASE WHEN c.first_day > scope.first_day + 31 THEN 'LOOK'
                         ELSE 'OK' END
                WHEN c.first_day <= scope.first_day THEN 'OK'
                WHEN c.printed_period AND c.prior_printed THEN
                    CASE WHEN c.days_missing = 0 OR c.days_missing = -1 THEN 'OK'
                         ELSE 'LOOK' END
                -- An equal balance shows that an unprinted gap was quiet.
                WHEN c.continues THEN 'OK'
                WHEN c.days_missing >= 28 THEN 'LOOK' ELSE 'OK' END,
           CASE WHEN c.prior_last_day IS NULL THEN 'first statement of this account'
                WHEN c.days_missing < 0 THEN 'starts before the previous one ends'
                ELSE c.days_missing || ' days without a statement before this one'
           END, NULL::numeric, NULL::numeric
    FROM compared AS c CROSS JOIN scope
    UNION ALL
    SELECT 'newest statement', reader, account, reader || '/' || account,
           max(last_day),
           CASE WHEN current_date - max(last_day) > 65 THEN 'LOOK' ELSE 'OK' END,
           'last day that is stored', NULL, NULL
    FROM compared GROUP BY reader, account
    UNION ALL
    SELECT 'statement has an account', s.reader, NULL, s.statement_uuid::text,
           s.first_day, 'NOT CHECKED',
           'no transactions, so its account or date is unknown', NULL, NULL
    FROM quality.v_statements AS s CROSS JOIN scope
    WHERE (s.account IS NULL OR s.last_day IS NULL)
      AND (s.last_day IS NULL OR s.last_day >= scope.first_day)
    UNION ALL
    SELECT 'card payment left the bank', p.reader, p.account,
           p.source_record_id::text, p.transaction_date,
           CASE WHEN p.bank_rows >= p.card_rows OR g.transaction_date IS NOT NULL
                THEN 'OK'
                WHEN e.last_day IS NULL OR p.transaction_date + 5 > e.last_day
                THEN 'WAITING' ELSE 'LOOK' END,
           p.description, p.amount, NULL
    FROM payments AS p CROSS JOIN bank_end AS e
    LEFT JOIN paid_together AS g USING (transaction_date)
    UNION ALL
    -- Refunds and cashback. A payment with unknown wording would also be here.
    SELECT 'other card credits', reader, account, source_record_id::text,
           transaction_date, 'INFO', description, amount, NULL
    FROM card_credits WHERE NOT is_payment
    UNION ALL
    SELECT 'salary reached the bank', 'salary slip', NULL,
           s.statement_uuid::text, s.month,
           CASE WHEN s.slips_in_month > 1 OR s.bank_rows > 1 THEN 'LOOK'
                WHEN s.bank_rows = 1 THEN 'OK'
                WHEN e.last_day IS NULL OR s.month_end + 10 > e.last_day
                THEN 'WAITING' ELSE 'LOOK' END,
           s.slips_in_month || ' slips and ' || s.bank_rows || ' equal bank credits',
           s.net_pay, NULL
    FROM salaries AS s CROSS JOIN bank_end AS e
    UNION ALL
    SELECT 'card within its limit', c.reader, c.account, c.statement_uuid::text,
           c.last_day,
           CASE WHEN c.closing IS NULL OR m.credit_limit IS NULL THEN 'NOT CHECKED'
                WHEN c.closing > m.credit_limit THEN 'LOOK' ELSE 'OK' END,
           CASE WHEN c.closing IS NULL THEN 'the amount owed is not stored'
                WHEN m.credit_limit IS NULL THEN 'type the limit into card_limits'
                ELSE 'amount owed against the limit' END,
           m.credit_limit, c.closing
    FROM compared AS c
    LEFT JOIN LATERAL (
        SELECT k.credit_limit FROM quality.card_limits AS k
        WHERE k.reader = c.reader AND k.account_last4 = c.account_last4
          AND k.valid_from <= c.last_day
        ORDER BY k.valid_from DESC LIMIT 1
    ) AS l ON true
    -- The limit that the statement prints comes before a typed one.
    CROSS JOIN LATERAL (
        SELECT coalesce(c.credit_limit, l.credit_limit) AS credit_limit
    ) AS m
    WHERE c.kind = 'credit_card'
)
SELECT f.check_name, f.source, f.account, f.finding_date,
       CASE WHEN a.item IS NOT NULL AND f.result IN ('LOOK', 'NOT CHECKED')
            THEN 'ACCEPTED' ELSE f.result END AS result,
       f.finding, f.expected, f.actual, f.item, a.reason
FROM found AS f
LEFT JOIN quality.accepted_findings AS a
       ON a.check_name = f.check_name AND a.item = f.item;

-- The short answer. Accounts are numbered from the oldest for each reader.
CREATE VIEW quality.v_source_checks AS
SELECT check_name, source, account,
       CASE WHEN count(*) FILTER (WHERE result = 'LOOK') > 0 THEN 'LOOK'
            WHEN count(*) FILTER (WHERE result = 'NOT CHECKED') > 0 THEN 'NOT CHECKED'
            WHEN count(*) FILTER (WHERE result = 'WAITING') > 0 THEN 'WAITING'
            WHEN count(*) FILTER (WHERE result IN ('OK', 'ACCEPTED')) > 0 THEN 'OK'
            ELSE 'INFO' END AS status,
       count(*) AS items,
       count(*) FILTER (WHERE result = 'LOOK') AS look,
       count(*) FILTER (WHERE result = 'NOT CHECKED') AS not_checked,
       count(*) FILTER (WHERE result = 'WAITING') AS waiting,
       count(*) FILTER (WHERE result = 'ACCEPTED') AS accepted,
       string_agg(to_char(finding_date, 'YYYY-MM-DD'), ', ' ORDER BY finding_date)
           FILTER (WHERE result = 'LOOK') AS look_at
FROM quality.v_findings
GROUP BY check_name, source, account;
