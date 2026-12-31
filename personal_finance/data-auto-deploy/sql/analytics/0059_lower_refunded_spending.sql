-- The same as in 0055, and a refund that is linked to its purchase lowers the
-- category of that purchase, in the month of the refund.
--
-- Money by financial year, month, type, category and sub-category, with a
-- total at each level. An empty month is the whole year, and an empty category
-- or sub-category is the total of the level above it. Choose one level before
-- adding anything up.
CREATE OR REPLACE VIEW analytics.v_breakdown AS
WITH due_links AS (
    SELECT transaction_id, sum(amount) AS amount
    FROM ledger.links
    WHERE status = 'confirmed' AND due_id IS NOT NULL
    GROUP BY transaction_id
), written_off AS (
    SELECT transaction_id, sum(amount) AS amount
    FROM ledger.v_written_off
    GROUP BY transaction_id
), deposit_interest AS (
    -- What a person typed wins over the estimate.
    SELECT t.transaction_id, coalesce(f.interest, f.estimated_interest) AS amount
    FROM ledger.v_transactions AS t
    JOIN ledger.fixed_deposits AS f
      ON f.source_record_id = t.source_record_id
      OR (t.source_record_id IS NULL AND f.notification_id = t.notification_id)
    WHERE t.type = 'redemption' AND t.category = 'Fixed deposits'
      AND f.kind = 'returned'
      AND coalesce(f.interest, f.estimated_interest) > 0
), refunded AS (
    SELECT l.transaction_id, p.category, p.sub_category, l.amount
    FROM ledger.links AS l
    JOIN ledger.v_transactions AS t USING (transaction_id)
    JOIN ledger.v_transactions AS p
      ON p.transaction_id = l.other_transaction_id
    WHERE l.status <> 'rejected' AND t.type = 'refund' AND p.type = 'expense'
), refunded_totals AS (
    SELECT transaction_id, sum(amount) AS amount
    FROM refunded
    GROUP BY transaction_id
), rows AS (
    SELECT t.transaction_date, t.currency, t.is_final,
           coalesce(t.type, 'not decided') AS type,
           coalesce(t.category, 'Not decided') AS category,
           coalesce(t.sub_category, 'Not decided') AS sub_category,
           -- What is linked to a person or a loan is never spending or income,
           -- even if the category still says so.
           CASE WHEN t.type IN ('expense', 'income', 'refund', 'other')
                THEN t.amount - coalesce(d.amount, 0)
                     - coalesce(r.amount, 0)
                ELSE t.amount - coalesce(w.amount, 0)
                     - coalesce(i.amount, 0) END
           -- Income, refunds, redemptions and cash deposits count money that
           -- comes in. Everything else counts money that goes out.
           * CASE WHEN (t.direction = 'credit') = (coalesce(t.type, '') IN (
                      'income', 'refund', 'redemption', 'deposit'
                  )) THEN 1 ELSE -1 END AS amount
    FROM ledger.v_transactions AS t
    LEFT JOIN due_links AS d USING (transaction_id)
    LEFT JOIN written_off AS w USING (transaction_id)
    LEFT JOIN deposit_interest AS i USING (transaction_id)
    LEFT JOIN refunded_totals AS r USING (transaction_id)
    WHERE t.match_state <> 'review'
    UNION ALL
    SELECT t.transaction_date, t.currency, t.is_final, 'expense',
           'Miscellaneous', 'Other', w.amount
    FROM ledger.v_transactions AS t
    JOIN written_off AS w USING (transaction_id)
    WHERE t.match_state <> 'review'
    UNION ALL
    SELECT t.transaction_date, t.currency, t.is_final, 'income',
           'Deposit and bond interest', 'Fixed deposit', i.amount
    FROM ledger.v_transactions AS t
    JOIN deposit_interest AS i USING (transaction_id)
    WHERE t.match_state <> 'review'
    UNION ALL
    SELECT t.transaction_date, t.currency, t.is_final, 'expense', r.category,
           r.sub_category, -r.amount
    FROM ledger.v_transactions AS t
    JOIN refunded AS r USING (transaction_id)
    WHERE t.match_state <> 'review'
), dated AS (
    SELECT rows.*,
           date_trunc('month', transaction_date)::date AS month,
           -- The financial year starts in April.
           extract(year FROM transaction_date - interval '3 months')::integer
               AS first_year
    FROM rows
    WHERE amount <> 0
)
SELECT 'FY' || first_year || '-' || right((first_year + 1)::text, 2)
           AS financial_year,
       month,
       CASE WHEN grouping(category) = 1 THEN 'type'
            WHEN grouping(sub_category) = 1 THEN 'category'
            ELSE 'sub-category' END AS level,
       type, category, sub_category, currency,
       coalesce(sum(amount) FILTER (WHERE is_final), 0) AS amount,
       coalesce(sum(amount) FILTER (WHERE NOT is_final), 0)
           AS amount_in_alerts,
       count(*) AS transactions
FROM dated
GROUP BY first_year, currency, ROLLUP (month),
         ROLLUP (type, category, sub_category)
HAVING grouping(type) = 0
ORDER BY first_year DESC, month NULLS FIRST, type, category NULLS FIRST,
         sub_category NULLS FIRST, currency;
