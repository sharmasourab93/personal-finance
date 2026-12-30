-- Read-only review after a load. Each row is a separate check, never a total
-- to add to other checks. Only aggregate counts leave Aurora. A missing
-- population must be investigated against the expected source inventory.
-- quality.v_findings starts in April 2025. Use statement end dates for cycles
-- that straddle 1 April. Check both sides of the year boundary for continuity.
WITH clock AS (
    SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata')::date AS today
), fy AS (
    SELECT today, make_date(extract(year FROM today - interval '3 months')::int,
                            4, 1) AS first_day
    FROM clock
), findings AS (
    SELECT f.check_name, f.result, coalesce(v.kind, 'all') AS family
    FROM quality.v_findings AS f
    LEFT JOIN quality.v_statements AS v
        ON f.check_name IN ('rows add up', 'balance continues', 'no month missing',
                            'statement has an account', 'card within its limit')
       AND v.statement_uuid::text = f.item
    CROSS JOIN fy
    -- The newest statement can be from an earlier year if an account stopped,
    -- and a statement without rows has no date. Always show both.
    WHERE f.check_name = 'newest statement'
       OR coalesce(v.last_day, f.finding_date) IS NULL
       OR coalesce(v.last_day, f.finding_date) BETWEEN fy.first_day AND fy.today
), bank AS (
    SELECT t.transaction_date, t.running_balance,
           lag(t.running_balance, 1, v.opening) OVER (
               PARTITION BY t.statement_uuid ORDER BY t.source_record_id
           ) + CASE t.direction WHEN 'credit' THEN t.amount
                                WHEN 'debit' THEN -t.amount END AS expected
    FROM source.source_tracker AS t
    JOIN quality.v_statements AS v USING (statement_uuid)
    WHERE v.kind = 'bank_account'
), movements AS (
    SELECT t.*, b.status, b.statement_period_start, b.statement_period_end
    FROM source.source_tracker AS t
    LEFT JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    CROSS JOIN fy
    WHERE t.transaction_date BETWEEN fy.first_day AND fy.today
), months AS (
    SELECT m::date AS month
    FROM fy CROSS JOIN LATERAL generate_series(
        fy.first_day::timestamp, date_trunc('month', fy.today::timestamp)
            - interval '1 month', interval '1 month'
    ) AS m
), coverage AS (
    SELECT m.month, s.family, count(b.statement_uuid) AS documents,
           max(max(b.statement_period_end)) OVER (PARTITION BY s.family) AS latest
    FROM months AS m
    CROSS JOIN (VALUES ('salary_slip'), ('cas')) AS s(family)
    LEFT JOIN source.bookkeeper_tracker AS b
        ON b.status = 'COMPLETED' AND b.statement_type = s.family
       AND CASE WHEN s.family = 'salary_slip' THEN b.statement_period_start = m.month
            ELSE date_trunc('month', b.statement_period_end::timestamp)::date = m.month
           END
    GROUP BY m.month, s.family
), pension AS (
    -- Only a printed holding proves a tier was included. A partial final
    -- month is still open even if its first day is in a portal export.
    SELECT DISTINCT b.statement_metadata ->> 'account_group' AS account_group,
           p.tier, b.statement_period_start AS first_day,
           b.statement_period_end AS last_day
    FROM source.pension_source_tracker AS p
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE b.status = 'COMPLETED' AND p.kind = 'holding'
), tier_months AS (
    SELECT t.tier, m.month, t.latest, count(p.first_day) AS documents
    FROM (SELECT account_group, tier, min(first_day) AS earliest,
                 max(last_day) AS latest FROM pension GROUP BY 1, 2) AS t
    JOIN months AS m ON m.month >= date_trunc('month', t.earliest::timestamp)
    LEFT JOIN pension AS p ON p.account_group = t.account_group AND p.tier = t.tier
        AND p.first_day <= m.month
        AND p.last_day >= (m.month + interval '1 month')::date - 1
    GROUP BY t.account_group, t.tier, m.month, t.latest
), checks AS (
    SELECT family, check_name AS test, result AS outcome, count(*) AS items
    FROM findings GROUP BY 1, 2, 3
    UNION ALL
    SELECT 'bank_account', 'running balance',
           CASE WHEN expected IS NULL OR running_balance IS NULL THEN 'NOT CHECKED'
                WHEN expected = running_balance THEN 'OK' ELSE 'LOOK' END, count(*)
    FROM bank CROSS JOIN fy WHERE transaction_date BETWEEN first_day AND today
    GROUP BY 3
    UNION ALL
    SELECT statement_type, 'transaction validity',
           -- A card can print a line of zero.
           CASE WHEN status IS DISTINCT FROM 'COMPLETED'
                     OR (amount = 0 AND statement_type <> 'credit_card')
                     OR direction NOT IN ('credit', 'debit') THEN 'LOOK'
                ELSE 'OK' END, count(*)
    FROM movements GROUP BY 1, 3
    UNION ALL
    SELECT statement_type, 'transaction period',
           CASE WHEN statement_period_start IS NULL OR statement_period_end IS NULL
                    THEN 'NOT CHECKED'
                WHEN transaction_date BETWEEN statement_period_start AND statement_period_end
                    THEN 'OK'
                -- The SBI Card reader marks the rows that it accepts a day early.
                WHEN transaction_date = statement_period_start - 1
                     AND raw_fields -> 'metadata' ->> 'days_before_statement_period' = '1'
                    THEN 'OK' ELSE 'LOOK' END, count(*)
    FROM movements GROUP BY 1, 3
    UNION ALL
    SELECT family, 'closed month coverage',
           CASE WHEN documents > 1 THEN 'LOOK'
                WHEN documents > 0 THEN 'OK'
                WHEN month > latest AND month >= (SELECT date_trunc('month', today::timestamp)
                      - interval '1 month' FROM fy) THEN 'WAITING'
                ELSE 'LOOK' END, count(*)
    FROM coverage GROUP BY 1, 3
    UNION ALL
    SELECT 'NPS tier ' || tier, 'closed month coverage',
           CASE WHEN documents > 0 THEN 'OK'
                WHEN month > latest AND month >= (SELECT date_trunc('month', today::timestamp)
                      - interval '1 month' FROM fy) THEN 'WAITING'
                ELSE 'LOOK' END, count(*)
    FROM tier_months GROUP BY 1, 3
    UNION ALL
    SELECT 'salary', 'net pay',
           CASE WHEN gross - total_deductions = net_pay THEN 'OK' ELSE 'LOOK' END,
           count(*)
    FROM source.v_salary_by_month CROSS JOIN fy
    WHERE month BETWEEN first_day AND today GROUP BY 3
    UNION ALL
    SELECT 'salary', 'year to date',
           CASE statement_metadata ->> 'year_to_date_check'
                WHEN 'MATCHED' THEN 'OK' WHEN 'MISMATCH' THEN 'LOOK'
                ELSE 'NOT CHECKED' END, count(*)
    FROM source.bookkeeper_tracker CROSS JOIN fy
    WHERE status = 'COMPLETED' AND statement_type = 'salary_slip'
      AND statement_period_start BETWEEN first_day AND today GROUP BY 3
    UNION ALL
    SELECT 'epf', 'slip agreement',
           CASE WHEN slip_amount IS NULL THEN 'NOT CHECKED'
                WHEN amount = slip_amount THEN 'OK' ELSE 'LOOK' END, count(*)
    FROM source.v_epf_salary_check CROSS JOIN fy
    WHERE salary_month BETWEEN first_day AND today GROUP BY 3
    UNION ALL
    SELECT 'share plan', 'purchase units',
           CASE WHEN units IS NULL THEN 'NOT CHECKED' ELSE 'OK' END, count(*)
    FROM source.share_plan_transactions CROSS JOIN fy
    WHERE kind = 'buy' AND transaction_date BETWEEN first_day AND today GROUP BY 3
    UNION ALL
    SELECT 'loan', 'instalment amount',
           CASE WHEN bank_record_id IS NULL THEN 'NOT CHECKED'
                WHEN bank_difference = 0 THEN 'OK' ELSE 'LOOK' END, count(*)
    FROM source.v_loan_payments CROSS JOIN fy
    WHERE payment_month BETWEEN first_day AND today GROUP BY 3
    UNION ALL
    SELECT family, 'bank link present',
           CASE WHEN bank_record_id IS NULL THEN 'NOT CHECKED'
                WHEN s.statement_type IS DISTINCT FROM 'bank_account'
                     OR b.status IS DISTINCT FROM 'COMPLETED'
                     OR s.direction <> expected_direction
                     OR (family = 'ppf' AND s.amount <> link.amount) THEN 'LOOK'
                ELSE 'OK' END, count(*)
    FROM (
        SELECT 'ppf' AS family, transaction_date, bank_record_id, amount,
               'debit' AS expected_direction FROM source.retirement_transactions
        WHERE account = 'ppf' AND kind = 'deposit'
        UNION ALL
        SELECT 'us deposit', transaction_date, bank_record_id, amount, 'debit'
        FROM source.us_transactions WHERE kind = 'deposit'
        UNION ALL
        SELECT 'bond', transaction_date, bank_record_id, amount,
               CASE WHEN kind = 'buy' THEN 'debit' ELSE 'credit' END
        FROM source.bond_transactions
    ) AS link
    LEFT JOIN source.source_tracker AS s ON s.source_record_id = link.bank_record_id
    LEFT JOIN source.bookkeeper_tracker AS b ON b.statement_uuid = s.statement_uuid
    CROSS JOIN fy WHERE link.transaction_date BETWEEN first_day AND today
    GROUP BY 1, 3
    UNION ALL
    SELECT 'metal', 'purchase total',
           CASE WHEN total IS NULL THEN 'NOT CHECKED' ELSE 'OK' END, count(*)
    FROM source.metal_purchases CROSS JOIN fy
    WHERE purchased_on BETWEEN first_day AND today GROUP BY 3
    UNION ALL
    SELECT statement_type, 'reported reconciliation',
           CASE statement_metadata ->> 'reported_check'
                WHEN 'MATCHED' THEN 'OK' WHEN 'ROUNDING_DIFFERENCE' THEN 'INFO'
                WHEN 'MISMATCH' THEN 'LOOK' ELSE 'NOT CHECKED' END, count(*)
    FROM source.bookkeeper_tracker CROSS JOIN fy
    WHERE status = 'COMPLETED' AND statement_type IN ('cas', 'contract_note')
      AND statement_period_end BETWEEN first_day AND today GROUP BY 1, 3
    UNION ALL
    SELECT 'US dividends', 'tax evidence',
           CASE WHEN EXISTS (
               SELECT 1 FROM source.us_transactions AS t
               WHERE t.kind = 'tax' AND t.symbol = d.symbol
                 AND abs(t.transaction_date - d.transaction_date) <= 1
           ) THEN 'OK' ELSE 'NOT CHECKED' END, count(*)
    FROM source.us_transactions AS d CROSS JOIN fy
    WHERE d.kind = 'dividend' AND d.transaction_date BETWEEN first_day AND today
    GROUP BY 3
    UNION ALL
    SELECT 'intake (all years)', 'failed documents', 'LOOK', count(*)
    FROM source.bookkeeper_tracker WHERE status IN ('FAILED', 'RETRYABLE_FAILED')
    UNION ALL
    SELECT 'alerts', 'provisional only', 'INFO', count(*)
    FROM source.transaction_notifications CROSS JOIN fy
    WHERE transaction_date BETWEEN first_day AND today AND verification_status = 'PROVISIONAL'
    UNION ALL
    SELECT 'intake (all years)', 'expired leases', 'LOOK', count(*)
    FROM source.bookkeeper_tracker
    WHERE status = 'IN_PROGRESS' AND lease_expires_at < CURRENT_TIMESTAMP
    UNION ALL
    SELECT 'intake (all years)', 'revision conflicts', 'LOOK', count(*)
    FROM source.bookkeeper_tracker WHERE error_code = 'statement_revision_conflict'
)
SELECT family, test, outcome, items FROM checks
WHERE items > 0 ORDER BY family, test, outcome;
