-- Run after 0022. Three read-only results that help to find the bank row of
-- each bond payment. They print private values, so do not share them. A person
-- confirms each match.

-- Bank credits that equal one interest payment of a bond, to within one rupee.
-- The units are the ones held on the date of the credit.
SELECT b.bond_code, s.source_record_id, s.institution_code, s.transaction_date,
       s.amount, s.description
FROM source.source_tracker AS s
JOIN source.bookkeeper_tracker AS k USING (statement_uuid)
CROSS JOIN source.bonds AS b
CROSS JOIN LATERAL (
    SELECT sum(CASE WHEN t.kind = 'buy' THEN t.units ELSE -t.units END) AS units
    FROM source.bond_transactions AS t
    WHERE t.bond_code = b.bond_code AND t.kind <> 'interest'
      AND t.transaction_date < s.transaction_date
) AS held
WHERE k.status = 'COMPLETED' AND s.statement_type = 'bank_account'
  AND s.direction = 'credit'
  AND abs(s.amount - held.units * b.face_value * b.interest_percent
                     / 100 / b.payments_per_year) <= 1
ORDER BY b.bond_code, s.transaction_date;

-- Bank credits whose text names a gold bond or the issuer of a bond.
SELECT DISTINCT s.source_record_id, s.institution_code, s.transaction_date,
       s.amount, s.description
FROM source.source_tracker AS s
JOIN source.bookkeeper_tracker AS k USING (statement_uuid)
LEFT JOIN source.bonds AS b
       ON strpos(lower(s.description), lower(split_part(b.issuer, ' ', 1))) > 0
WHERE k.status = 'COMPLETED' AND s.statement_type = 'bank_account'
  AND s.direction = 'credit'
  AND (b.bond_code IS NOT NULL
       OR s.description ~* '\m(sgb|gold ?bond|sovereign|ncd|debenture)')
ORDER BY s.transaction_date, s.source_record_id;

-- Closed bonds with units left. Their sale or repayment is not recorded.
SELECT bond_code, units
FROM source.v_bond_holdings
WHERE status = 'closed' AND units <> 0
ORDER BY bond_code;
