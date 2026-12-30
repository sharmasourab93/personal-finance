-- Portal exports span a financial year through a specific reporting date.
-- Keep every source row. Select one document per account, tier and month,
-- including quiet months. A later YTD export supersedes an earlier one.
ALTER TABLE source.pension_source_tracker
    DROP CONSTRAINT pension_source_tracker_frequency_check,
    ADD CONSTRAINT pension_source_tracker_frequency_check
        CHECK (frequency IN ('monthly', 'annual', 'ytd'));

CREATE OR REPLACE VIEW source.v_pension_movements AS
WITH periods AS (
    SELECT DISTINCT p.statement_uuid, p.tier, p.frequency,
           b.statement_metadata ->> 'account_group' AS account_group,
           b.statement_period_start AS first_day, b.statement_period_end AS last_day
    FROM source.pension_source_tracker AS p
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE b.status = 'COMPLETED' AND p.kind = 'holding'
), coverage AS (
    SELECT p.*, m::date AS month,
           row_number() OVER (
               PARTITION BY p.account_group, p.tier, m
               ORDER BY CASE p.frequency WHEN 'monthly' THEN 1
                                         WHEN 'annual' THEN 2 ELSE 3 END,
                        p.last_day DESC, p.statement_uuid
           ) AS priority
    FROM periods AS p
    CROSS JOIN LATERAL generate_series(
        date_trunc('month', p.first_day::timestamp),
        date_trunc('month', p.last_day::timestamp),
        interval '1 month'
    ) AS m
)
SELECT e.statement_uuid, e.source_row_locator, c.account_group, e.frequency,
       c.month, e.kind, e.tier, e.scheme, e.scheme_name, e.as_of,
       e.description, e.employee_amount, e.employer_amount, e.amount, e.nav,
       e.units
FROM source.pension_source_tracker AS e
JOIN coverage AS c ON c.statement_uuid = e.statement_uuid AND c.tier = e.tier
    AND c.month = date_trunc('month', e.as_of::timestamp)::date
WHERE e.kind <> 'holding' AND c.priority = 1;
