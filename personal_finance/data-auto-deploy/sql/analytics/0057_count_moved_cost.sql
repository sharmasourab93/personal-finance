-- The same as in 0045, for a change that moves cost without units.
--
-- Every purchase, sale and other change of an asset, newest first.
CREATE OR REPLACE VIEW analytics.v_investment_transactions AS
SELECT e.entry_id, e.entry_date, a.name, c.category, c.sub_category, e.kind,
       e.units, a.unit, e.amount, a.currency, e.charges,
       CASE WHEN a.unit <> 'money' THEN e.amount / nullif(abs(e.units), 0) END AS price,
       e.exchange_rate, e.paid_from,
       EXISTS (
           SELECT 1 FROM ledger.links AS l
           WHERE l.entry_id = e.entry_id AND l.status = 'confirmed'
       ) AS payment_found,
       e.source_table, e.source_key, e.note
FROM ledger.asset_entries AS e
JOIN ledger.assets AS a USING (asset_id)
JOIN ledger.categories AS c USING (category_id)
ORDER BY e.entry_date DESC, e.entry_id DESC;

-- What is held of each asset. The value today needs prices, which come later.
CREATE OR REPLACE VIEW analytics.v_holdings AS
SELECT a.asset_id, a.name, c.category, c.sub_category,
       -- Still held. An asset that was sold is false.
       a.is_active AND coalesce(sum(e.units), 0) > 0 AS is_live,
       coalesce(sum(e.units), 0) AS held, a.unit, a.currency,
       coalesce(
           sum(e.amount) FILTER (
               WHERE e.kind IN ('opening', 'buy', 'deposit', 'change')
           ),
           0
       ) AS money_put_in,
       coalesce(
           sum(e.amount) FILTER (WHERE e.kind IN ('sell', 'withdrawal')), 0
       ) AS money_taken_out,
       -- The two amounts are too low when this is not zero.
       count(*) FILTER (
           WHERE e.amount IS NULL AND e.kind IN (
               'opening', 'buy', 'deposit', 'sell', 'withdrawal'
           )
       ) AS unknown_amounts,
       min(e.entry_date) AS first_change, max(e.entry_date) AS last_change,
       a.purpose, a.price_code, a.expense_ratio
FROM ledger.assets AS a
JOIN ledger.categories AS c USING (category_id)
LEFT JOIN ledger.asset_entries AS e USING (asset_id)
GROUP BY a.asset_id, c.category_id
ORDER BY is_live DESC, c.category, c.sub_category, a.name;
