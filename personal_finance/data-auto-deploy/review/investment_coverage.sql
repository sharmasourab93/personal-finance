-- Run after 0018. Six read-only results that contain no account data. Failed files without a known family stay unclassified.
-- Never infer a family from a filename or count a duplicate as a posting.
WITH outcomes AS (
    SELECT coalesce(b.statement_type, original.statement_type,
                    CASE WHEN b.document_type = 'INVESTMENT_EMAIL' THEN 'unclassified_email'
                         ELSE 'unclassified_pdf' END) AS family,
           b.status
    FROM source.bookkeeper_tracker b
    LEFT JOIN source.bookkeeper_tracker original ON b.duplicate_of=original.statement_uuid
    WHERE b.document_type='INVESTMENT_EMAIL'
       OR coalesce(b.statement_type, original.statement_type)
          IN ('broker_ledger','contract_note','cas')
       OR (b.document_type='STATEMENT' AND b.status IN ('FAILED','RETRYABLE_FAILED','IN_PROGRESS')
           AND b.s3_key LIKE '%/statements/investments/%')
)
SELECT family,status,count(*) AS documents FROM outcomes GROUP BY family,status ORDER BY family,status;

-- Each family counts by the date that it prints. These answer different
-- questions, so do not add them together. A March account statement repeats the
-- movements of the financial year, so those months are counted twice.
WITH records AS (
    SELECT b.statement_type AS family, 'transaction' AS month_basis,
           date_trunc('month',r.transaction_date::timestamp)::date AS first_day
    FROM source.source_tracker r JOIN source.bookkeeper_tracker b USING(statement_uuid)
    WHERE b.status='COMPLETED' AND b.statement_type='broker_ledger'
    UNION ALL
    SELECT b.statement_type, 'receipt_utc',
           date_trunc('month',r.received_at AT TIME ZONE 'UTC')::date
    FROM source.investment_source_tracker r JOIN source.bookkeeper_tracker b USING(statement_uuid)
    WHERE b.status='COMPLETED' AND b.document_type='INVESTMENT_EMAIL'
    UNION ALL
    SELECT b.statement_type, 'trade', date_trunc('month',r.trade_date::timestamp)::date
    FROM source.trade_source_tracker r JOIN source.bookkeeper_tracker b USING(statement_uuid)
    WHERE b.status='COMPLETED'
    UNION ALL
    SELECT b.statement_type || '_charges', 'trade',
           date_trunc('month',b.statement_period_start::timestamp)::date
    FROM source.charge_source_tracker r JOIN source.bookkeeper_tracker b USING(statement_uuid)
    WHERE b.status='COMPLETED'
    UNION ALL
    SELECT b.statement_type || '_' || r.kind,
           CASE WHEN r.kind IN ('holding','fund_holding') THEN 'as_of' ELSE 'movement' END,
           date_trunc('month',r.as_of::timestamp)::date
    FROM source.asset_source_tracker r JOIN source.bookkeeper_tracker b USING(statement_uuid)
    WHERE b.status='COMPLETED'
)
SELECT family,month_basis,first_day,count(*) AS row_count
FROM records GROUP BY family,month_basis,first_day ORDER BY family,month_basis,first_day;

-- Only interior missing weeks are observable. No assumed start or end date.
WITH periods AS (
    SELECT statement_metadata->>'account_group' AS account_group,
           statement_period_start AS first_day
    FROM source.bookkeeper_tracker
    WHERE status='COMPLETED' AND statement_type='broker_ledger'
      AND nullif(statement_metadata->>'account_group','') IS NOT NULL
      AND statement_period_start IS NOT NULL
), expected AS (
    SELECT account_group,
           generate_series(min(first_day)::timestamp,max(first_day)::timestamp,interval '7 days')::date AS first_day
    FROM periods GROUP BY account_group
)
SELECT first_day AS missing_week_start,count(*) AS affected_accounts
FROM expected LEFT JOIN periods USING(account_group,first_day)
WHERE periods.account_group IS NULL GROUP BY first_day ORDER BY first_day;

-- Missing receipt months describe absence of evidence, never a missing order.
WITH months AS (
    SELECT DISTINCT report_type,
           date_trunc('month',received_at AT TIME ZONE 'UTC')::date AS first_day
    FROM source.investment_source_tracker JOIN source.bookkeeper_tracker USING(statement_uuid)
    WHERE status='COMPLETED'
), expected AS (
    SELECT report_type,
           generate_series(min(first_day)::timestamp,max(first_day)::timestamp,interval '1 month')::date AS first_day
    FROM months GROUP BY report_type
)
SELECT report_type, first_day AS no_report_received
FROM expected LEFT JOIN months USING(report_type,first_day)
WHERE months.report_type IS NULL ORDER BY report_type,first_day;

-- Reconciliation exceptions. Results are counts to avoid printing account data.
WITH checks AS (
    SELECT statement_type AS family,reconciliation_status AS outcome
    FROM source.v_statement_summary
    WHERE status='COMPLETED' AND statement_type='broker_ledger'
    UNION ALL
    SELECT statement_type,coalesce(statement_metadata->>'reported_check','NOT_CHECKED')
    FROM source.bookkeeper_tracker
    WHERE status='COMPLETED'
      AND (document_type='INVESTMENT_EMAIL' OR statement_type IN ('contract_note','cas'))
)
SELECT family,outcome,count(*) AS documents FROM checks WHERE outcome<>'MATCHED'
GROUP BY family,outcome ORDER BY family,outcome;

-- Months without an account statement, between the first and the last one.
-- A March statement covers the whole financial year, so use the last month.
-- A missing contract note is not visible: a day without one may have no trades.
WITH months AS (
    SELECT DISTINCT date_trunc('month',statement_period_end::timestamp)::date AS first_day
    FROM source.bookkeeper_tracker
    WHERE status='COMPLETED' AND statement_type='cas' AND statement_period_end IS NOT NULL
), expected AS (
    SELECT generate_series(min(first_day)::timestamp,max(first_day)::timestamp,interval '1 month')::date AS first_day
    FROM months
)
SELECT first_day AS missing_statement_month
FROM expected LEFT JOIN months USING(first_day)
WHERE months.first_day IS NULL ORDER BY first_day;
