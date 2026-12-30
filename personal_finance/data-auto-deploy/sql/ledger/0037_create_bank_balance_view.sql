-- The balance that each bank printed last, and the day it is for. It reads only
-- the source schema, and the account balances are checked against it.
CREATE VIEW ledger.v_bank_balances AS
SELECT DISTINCT ON (b.institution_code)
       b.institution_code,
       (b.statement_metadata ->> 'closing_balance')::numeric AS balance,
       coalesce(b.statement_period_end, r.last_day) AS as_of
FROM source.bookkeeper_tracker AS b
-- Some readers store no period, so use the date of the last row.
LEFT JOIN LATERAL (
    SELECT max(s.transaction_date) AS last_day
    FROM source.source_tracker AS s
    WHERE s.statement_uuid = b.statement_uuid
) AS r ON true
WHERE b.status = 'COMPLETED'
  AND b.statement_type = 'bank_account'
  AND b.statement_metadata ->> 'closing_balance' IS NOT NULL
  AND coalesce(b.statement_period_end, r.last_day) IS NOT NULL
ORDER BY b.institution_code, as_of DESC, b.completed_at DESC;
