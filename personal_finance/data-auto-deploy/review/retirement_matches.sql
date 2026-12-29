-- Run after 0024. Four read-only results. The first prints private values, so
-- do not share it. A person confirms each match.

-- Bank payments that equal a PPF deposit, up to ten days around it.
SELECT t.transaction_id, t.transaction_date, s.source_record_id,
       s.institution_code, s.transaction_date AS bank_date, s.amount,
       s.description
FROM source.retirement_transactions AS t
JOIN source.source_tracker AS s
  ON s.amount = t.amount AND s.direction = 'debit'
 AND s.transaction_date BETWEEN t.transaction_date - 10 AND t.transaction_date + 10
JOIN source.bookkeeper_tracker AS k USING (statement_uuid)
WHERE t.account = 'ppf' AND t.kind = 'deposit' AND k.status = 'COMPLETED'
  AND s.statement_type = 'bank_account'
ORDER BY t.transaction_date, s.source_record_id;

-- PPF deposits without a confirmed bank row.
SELECT transaction_id, transaction_date
FROM source.retirement_transactions
WHERE account = 'ppf' AND kind = 'deposit' AND bank_record_id IS NULL
ORDER BY transaction_date;

-- EPF months that differ from their slip. This must be empty.
SELECT salary_month, share FROM source.v_epf_salary_check
WHERE slip_amount IS NOT NULL AND amount <> slip_amount
ORDER BY salary_month, share;

-- Share plan months without units.
SELECT salary_month, share FROM source.v_share_plan_salary_check
WHERE kind = 'buy' AND units IS NULL
ORDER BY salary_month, share;
