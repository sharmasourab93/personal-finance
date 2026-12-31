-- The interest inside a returned deposit, as the job estimates it. The amount
-- that a person types stays in interest, and always wins.
ALTER TABLE ledger.fixed_deposits
    ADD COLUMN estimated_interest numeric,
    ADD CONSTRAINT fixed_deposits_estimated_interest_check CHECK (
        estimated_interest IS NULL
        OR (kind = 'returned' AND estimated_interest BETWEEN 0 AND amount)
    );

-- The same as in 0038, and estimated interest counts until the real amount is
-- typed. is_exact stays false until then.
CREATE OR REPLACE VIEW ledger.v_fixed_deposits AS
SELECT f.fd_entry_id, f.institution_code, f.for_emergency,
       f.transaction_date, f.kind,
       f.amount, f.interest,
       CASE WHEN f.transaction_date >= o.transaction_date THEN
           sum(CASE WHEN f.kind = 'returned'
                    THEN coalesce(f.interest, f.estimated_interest, 0)
                         - f.amount
                    ELSE f.amount END)
               FILTER (WHERE f.transaction_date >= o.transaction_date) OVER w
       END AS in_deposits,
       CASE WHEN f.transaction_date >= o.transaction_date THEN
           count(*) FILTER (
               WHERE f.kind = 'returned' AND f.interest IS NULL
                 AND f.transaction_date >= o.transaction_date
           ) OVER w = 0
       END AS is_exact,
       f.interest_rate, f.note, f.estimated_interest
FROM ledger.fixed_deposits AS f
LEFT JOIN ledger.fixed_deposits AS o
       ON o.institution_code = f.institution_code
      AND o.for_emergency = f.for_emergency
      AND o.kind = 'opening'
WINDOW w AS (
    PARTITION BY f.institution_code, f.for_emergency
    ORDER BY f.transaction_date, f.kind <> 'opening', f.fd_entry_id
)
ORDER BY f.institution_code, f.for_emergency, f.transaction_date,
         f.kind <> 'opening', f.fd_entry_id;
