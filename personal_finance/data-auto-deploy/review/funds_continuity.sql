-- A weekly start advances by seven days, even if the statement omits Sunday.
-- No account keys, transaction descriptions or monetary amounts are returned.
WITH weeks AS (
    SELECT statement_period_start AS first_day, statement_period_end AS last_day,
           statement_metadata->>'account_group' AS account_group,
           (statement_metadata->>'opening_balance')::numeric AS opening,
           (statement_metadata->>'closing_balance')::numeric AS closing,
           statement_metadata->>'validated_empty' = 'true' AS empty_week,
           first_row.running_balance,
           CASE first_row.direction WHEN 'debit' THEN -first_row.amount
                                    WHEN 'credit' THEN first_row.amount END AS movement
    FROM source.bookkeeper_tracker AS document
    LEFT JOIN source.source_tracker AS first_row
      ON first_row.statement_uuid=document.statement_uuid AND first_row.source_row_locator='1'
    WHERE document.document_type='STATEMENT' AND document.statement_type='broker_ledger'
      AND document.status='COMPLETED'
), adjacent AS (
    SELECT *, lag(first_day) OVER w AS prior_start, lag(last_day) OVER w AS prior_end,
           lag(closing) OVER w AS prior_close
    FROM weeks
    WINDOW w AS (PARTITION BY account_group ORDER BY first_day, last_day)
), checks AS (
    SELECT first_day, last_day,
           CASE WHEN nullif(account_group,'') IS NULL OR first_day IS NULL OR last_day IS NULL THEN 'NOT_CHECKED'
                WHEN prior_start IS NULL THEN 'FIRST'
                WHEN prior_end IS NULL THEN 'NOT_CHECKED'
                WHEN first_day <= prior_end THEN 'OVERLAP'
                WHEN first_day > prior_start + 7 THEN 'GAP'
                WHEN first_day <> prior_start + 7 OR prior_close IS NULL THEN 'NOT_CHECKED'
                WHEN opening IS NOT NULL THEN
                    CASE WHEN prior_close = opening THEN 'MATCHED' ELSE 'BALANCE_BREAK' END
                -- No printed opening. Check the first running balance directly.
                WHEN empty_week AND closing IS NOT NULL AND movement IS NULL THEN
                    CASE WHEN prior_close = closing THEN 'MATCHED'
                         WHEN abs(prior_close - closing) < 0.015 THEN 'ROUNDING_DIFFERENCE'
                         ELSE 'BALANCE_BREAK' END
                WHEN NOT empty_week AND movement IS NOT NULL AND running_balance IS NOT NULL THEN
                    -- The older layout rounds its balances again in each week, so
                    -- two weeks can differ by one paisa.
                    CASE WHEN prior_close + movement = running_balance THEN 'MATCHED'
                         WHEN abs(prior_close + movement - running_balance) < 0.015 THEN 'ROUNDING_DIFFERENCE'
                         ELSE 'BALANCE_BREAK' END
                ELSE 'NOT_CHECKED' END AS check_result
    FROM adjacent
)
SELECT first_day, last_day, check_result, count(*) AS documents
FROM checks GROUP BY first_day, last_day, check_result ORDER BY first_day, last_day, check_result;
