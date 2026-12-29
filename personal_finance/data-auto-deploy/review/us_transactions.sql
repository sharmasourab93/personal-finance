-- Run after 0025. Read-only results for the US investment account. They print
-- private values, so do not share them.

-- Rows by kind and source, and the emails that could not be read.
SELECT kind, CASE WHEN statement_uuid IS NULL THEN 'by hand' ELSE 'email' END
           AS source,
       count(*) AS rows, min(transaction_date) AS first_date,
       max(transaction_date) AS last_date
FROM source.us_transactions
GROUP BY 1, 2
UNION ALL
SELECT 'not read', coalesce(error_code, status), count(*), NULL, NULL
FROM source.bookkeeper_tracker
WHERE document_type = 'INVESTMENT_EMAIL'
  AND (status <> 'COMPLETED' OR (institution_code = 'vested_email_v1'
       AND duplicate_of IS NULL AND NOT EXISTS (
           SELECT 1 FROM source.us_transactions AS u
           WHERE u.statement_uuid = bookkeeper_tracker.statement_uuid)))
GROUP BY 2
ORDER BY 1, 2;

-- Possible repeats: the same movement twice, such as an email sent again or a
-- row that was both emailed and typed. Dates can differ by a day.
SELECT a.kind, coalesce(a.symbol, a.name) AS fund, a.transaction_date,
       b.transaction_date AS other_date, a.amount,
       a.source_row_locator, b.source_row_locator AS other_locator
FROM source.us_transactions AS a
JOIN source.us_transactions AS b
  ON a.ctid < b.ctid AND a.kind = b.kind AND a.amount = b.amount
 AND a.units IS NOT DISTINCT FROM b.units
 AND (a.symbol = b.symbol OR a.symbol IS NULL OR b.symbol IS NULL)
 AND abs(a.transaction_date - b.transaction_date) <= 1
WHERE a.kind NOT IN ('interest', 'lending')
ORDER BY a.transaction_date, fund;

-- Funds with more units sold than bought, or without a symbol.
SELECT symbol, unmatched_name, units
FROM source.v_us_holdings
WHERE units < 0 OR symbol IS NULL
ORDER BY 1, 2;

-- Totals for each financial year, to compare with the yearly tax file. Some
-- dividends are never emailed, so type in the ones that are missing.
SELECT CASE WHEN extract(month FROM transaction_date) >= 4
            THEN extract(year FROM transaction_date)::integer
            ELSE extract(year FROM transaction_date)::integer - 1 END
           AS year_from_april,
       kind, count(*) AS rows, sum(amount) AS amount
FROM source.us_transactions
WHERE kind IN ('dividend', 'tax', 'interest', 'lending')
GROUP BY 1, 2 ORDER BY 1, 2;

-- Dividends without a tax row of the same fund within a day.
SELECT d.transaction_date, d.symbol, d.amount
FROM source.us_transactions AS d
WHERE d.kind = 'dividend' AND NOT EXISTS (
    SELECT 1 FROM source.us_transactions AS t
    WHERE t.kind = 'tax' AND t.symbol = d.symbol
      AND abs(t.transaction_date - d.transaction_date) <= 1)
ORDER BY 1, 2;

-- Deposits without a bank row, and the bank debits up to a week earlier that
-- give a likely rupee rate. A person confirms each match.
SELECT d.transaction_date AS deposit_date, d.amount AS deposit,
       d.source_row_locator, d.statement_uuid,
       s.source_record_id, s.institution_code, s.transaction_date, s.amount,
       round(s.amount / d.amount, 2) AS rate, s.description
FROM source.us_transactions AS d
LEFT JOIN (source.source_tracker AS s
           JOIN source.bookkeeper_tracker AS k
             ON k.statement_uuid = s.statement_uuid
            AND k.status = 'COMPLETED')
       ON s.statement_type = 'bank_account' AND s.direction = 'debit'
      AND s.transaction_date BETWEEN d.transaction_date - 7
                                 AND d.transaction_date
      AND s.amount / d.amount BETWEEN 75 AND 110
WHERE d.kind = 'deposit' AND d.bank_record_id IS NULL
ORDER BY d.transaction_date, d.source_row_locator, s.transaction_date,
         s.source_record_id;

-- The cash and units that the account should show.
SELECT 'cash' AS item, cash AS value, tax_known_to AS as_of,
       dividends_without_tax
FROM source.v_us_cash
UNION ALL
SELECT coalesce(symbol, unmatched_name), units, last_date, NULL
FROM source.v_us_holdings WHERE units <> 0
ORDER BY 1;
