-- CDSL prints only the units of a fund, so its entries have no amount. The newest
-- calculation of the gains knows what was paid or received, and what the units
-- held at the start have cost. The entries stay as their documents print them.
CREATE OR REPLACE VIEW analytics.v_holdings AS
WITH newest AS (
    SELECT max(calculation_id) AS calculation_id
    FROM ledger.gain_calculations
), details AS (
    SELECT d.entry_id, d.money
    FROM ledger.entry_details AS d
    JOIN newest USING (calculation_id)
), opening_costs AS (
    -- The purchases from before the ledger. The cost is empty when one of them
    -- is unknown.
    SELECT g.asset_id, sum(g.units) AS units,
           CASE WHEN count(*) = count(g.cost) THEN sum(g.cost) END AS cost
    FROM ledger.gain_lots AS g
    JOIN newest USING (calculation_id)
    WHERE g.bought_entry_id IS NULL
    GROUP BY g.asset_id
), entries AS (
    SELECT e.asset_id, e.entry_date, e.kind, e.units,
           coalesce(
               e.amount, d.money,
               -- Only when the purchases explain every unit.
               CASE WHEN e.kind = 'opening' AND o.units = e.units
                    THEN o.cost END
           ) AS amount
    FROM ledger.asset_entries AS e
    LEFT JOIN details AS d USING (entry_id)
    LEFT JOIN opening_costs AS o ON o.asset_id = e.asset_id
)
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
LEFT JOIN entries AS e USING (asset_id)
GROUP BY a.asset_id, c.category_id
ORDER BY is_live DESC, c.category, c.sub_category, a.name;
