-- Run after 0019. Four read-only results that contain no account data or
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
SELECT b.statement_metadata ->> 'frequency' AS frequency, p.tier, p.kind,
       count(*) AS row_count
FROM source.pension_source_tracker AS p
JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
WHERE b.status = 'COMPLETED'
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;

-- Months between the first and the last statement that no statement covers.
WITH periods AS (
    SELECT statement_metadata ->> 'account_group' AS account_group,
           statement_period_start AS first_day, statement_period_end AS last_day
    FROM source.bookkeeper_tracker
    WHERE status = 'COMPLETED' AND statement_type = 'pension_statement'
), months AS (
    SELECT account_group,
           generate_series(min(first_day)::timestamp, max(last_day)::timestamp,
                           interval '1 month')::date AS first_day
    FROM periods GROUP BY account_group
)
SELECT m.first_day AS missing_month
FROM months AS m
WHERE NOT EXISTS (
    SELECT 1 FROM periods AS p
    WHERE p.account_group = m.account_group
      AND m.first_day BETWEEN p.first_day AND p.last_day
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
           b.statement_metadata ->> 'frequency' AS frequency,
           b.statement_period_end AS last_day, p.tier, p.scheme, p.units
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
