-- The part of each payment that a person has given up on. Money that came back
-- covers the opening amount first, and then the oldest payments. An opening
-- amount has no payment here, so it is not listed.
CREATE VIEW ledger.v_written_off AS
WITH payments AS (
    SELECT l.due_id, l.link_id, l.transaction_id, l.amount, t.direction,
           t.transaction_date, d.opening_balance
    FROM ledger.dues AS d
    JOIN ledger.links AS l USING (due_id)
    JOIN ledger.transactions AS t USING (transaction_id)
    WHERE d.status = 'written off' AND d.kind IN ('lent', 'deposit paid')
      AND l.status = 'confirmed'
), returned AS (
    SELECT due_id, greatest(
               coalesce(sum(amount) FILTER (WHERE direction = 'credit'), 0)
               - max(opening_balance), 0
           ) AS amount
    FROM payments
    GROUP BY due_id
), given AS (
    SELECT p.due_id, p.transaction_id, p.amount,
           coalesce(sum(p.amount) OVER (
               PARTITION BY p.due_id ORDER BY p.transaction_date, p.link_id
               ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
           ), 0) AS earlier
    FROM payments AS p
    WHERE p.direction = 'debit'
), lost AS (
    SELECT g.due_id, g.transaction_id,
           g.amount - least(g.amount, greatest(r.amount - g.earlier, 0))
               AS amount
    FROM given AS g
    JOIN returned AS r USING (due_id)
)
SELECT due_id, transaction_id, amount FROM lost WHERE amount > 0;
