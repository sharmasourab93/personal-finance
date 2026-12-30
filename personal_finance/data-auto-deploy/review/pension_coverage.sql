-- Run after 0019. Five read-only results that contain no account data or
-- amounts. Failed files have no family yet, so count them by their folder.
SELECT coalesce(b.statement_type, original.statement_type, 'unclassified') AS family,
       coalesce(b.statement_metadata, original.statement_metadata) ->> 'frequency' AS frequency,
       b.status, count(*) AS documents
FROM source.bookkeeper_tracker AS b
LEFT JOIN source.bookkeeper_tracker AS original
       ON b.duplicate_of = original.statement_uuid
WHERE coalesce(b.statement_type, original.statement_type) = 'pension_statement'
   OR (b.document_type = 'STATEMENT' AND b.statement_type IS NULL
       AND b.duplicate_of IS NULL AND b.s3_key LIKE '%/statements/investments/%')
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;

-- Rows of each kind.
SELECT p.frequency, p.tier, p.kind,
       count(*) AS row_count
FROM source.pension_source_tracker AS p
JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
WHERE b.status = 'COMPLETED'
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;

-- Missing months by tier. A portal export may cover only one tier.
WITH periods AS (
    SELECT DISTINCT b.statement_metadata ->> 'account_group' AS account_group,
           p.tier, b.statement_period_start AS first_day, b.statement_period_end AS last_day
    FROM source.bookkeeper_tracker AS b
    JOIN source.pension_source_tracker AS p USING (statement_uuid)
    WHERE b.status = 'COMPLETED' AND p.kind = 'holding'
), months AS (
    SELECT account_group, tier,
           generate_series(min(first_day)::timestamp, max(last_day)::timestamp,
                           interval '1 month')::date AS first_day
    FROM periods GROUP BY account_group, tier
)
SELECT m.first_day AS missing_month, m.tier
FROM months AS m
WHERE m.first_day < date_trunc('month', CURRENT_DATE::timestamp) AND NOT EXISTS (
    SELECT 1 FROM periods AS p
    WHERE p.account_group = m.account_group AND p.tier = m.tier
      AND p.first_day <= m.first_day
      AND p.last_day >= (m.first_day + interval '1 month')::date - 1
)
ORDER BY missing_month;

-- Units held at the end of a statement that differ from the units at the start
-- of the next one of the same frequency. Expect no rows.
WITH openings AS (
    SELECT b.statement_metadata ->> 'account_group' AS account_group,
           b.statement_metadata ->> 'frequency' AS frequency,
           b.statement_period_start AS first_day,
           (t.item ->> 'tier')::integer AS tier, u.key AS scheme,
           u.value::numeric AS units
    FROM source.bookkeeper_tracker AS b
    CROSS JOIN LATERAL jsonb_array_elements(b.statement_metadata -> 'tiers') AS t(item)
    CROSS JOIN LATERAL jsonb_each_text(t.item -> 'opening_units') AS u
    WHERE b.status = 'COMPLETED' AND b.statement_type = 'pension_statement'
), closings AS (
    SELECT b.statement_metadata ->> 'account_group' AS account_group,
           p.frequency, b.statement_period_end AS last_day, p.tier, p.scheme, p.units
    FROM source.pension_source_tracker AS p
    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
    WHERE b.status = 'COMPLETED' AND p.kind = 'holding'
)
SELECT o.frequency, o.first_day, o.tier, o.scheme
FROM openings AS o
JOIN closings AS c
  ON c.account_group = o.account_group AND c.frequency = o.frequency
 AND c.tier = o.tier AND c.scheme = o.scheme AND c.last_day = o.first_day - 1
WHERE c.units <> o.units
ORDER BY o.first_day, o.tier, o.scheme;

-- Compare monthly statements with annual and year-to-date exports.
-- Each row counts entries
-- that only one of the two printed, for months that both cover. Expect no rows.
WITH statements AS (
    SELECT statement_uuid, statement_metadata ->> 'account_group' AS account_group,
           statement_metadata ->> 'frequency' AS frequency,
           statement_period_start AS first_day, statement_period_end AS last_day
    FROM source.bookkeeper_tracker
    WHERE status = 'COMPLETED' AND statement_type = 'pension_statement'
), pairs AS (
    SELECT DISTINCT m.statement_uuid AS monthly_uuid, a.statement_uuid AS annual_uuid,
           h.tier AS covered_tier,
           m.first_day, m.last_day
    FROM statements AS m
    JOIN statements AS a
      ON a.account_group = m.account_group AND a.frequency IN ('annual', 'ytd')
     AND m.first_day >= a.first_day AND m.last_day <= a.last_day
    JOIN source.pension_source_tracker AS h
      ON h.statement_uuid = a.statement_uuid AND h.kind = 'holding'
    JOIN source.pension_source_tracker AS mh
      ON mh.statement_uuid = m.statement_uuid AND mh.kind = 'holding' AND mh.tier = h.tier
    WHERE m.frequency = 'monthly'
), entries AS (
    SELECT x.monthly_uuid, x.annual_uuid, x.first_day, p.frequency, p.tier, p.kind, p.scheme, p.as_of,
           regexp_replace(p.description, '\s', '', 'g') AS description,
           p.employee_amount, p.employer_amount, p.amount, p.nav, p.units,
           count(*) AS copies
    FROM pairs AS x
    JOIN source.pension_source_tracker AS p
      ON p.statement_uuid IN (x.monthly_uuid, x.annual_uuid)
     AND p.tier = x.covered_tier
     AND p.kind <> 'holding' AND p.as_of BETWEEN x.first_day AND x.last_day
    GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14
), printed AS (
    SELECT first_day, tier, kind, min(frequency) AS only_in,
           count(*) AS sides, min(copies) AS fewest, max(copies) AS most
    FROM entries
    GROUP BY monthly_uuid, annual_uuid, first_day, tier, kind, scheme, as_of, description,
             employee_amount, employer_amount, amount, nav, units
)
SELECT first_day AS month, tier, kind,
       CASE WHEN sides = 1 THEN only_in ELSE 'both, different counts' END AS printed_in,
       count(*) AS row_count
FROM printed
WHERE sides = 1 OR fewest <> most
GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4;
