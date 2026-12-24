-- Read-only postcondition for the one-time SBI reconciliation.
WITH expected(period_start, period_end, rows_expected) AS (
    VALUES (date '2026-05-19', date '2026-06-18', 10),
           (date '2026-06-19', date '2026-07-18', 5),
           (date '2026-07-19', date '2026-08-18', 3),
           (date '2026-08-19', date '2026-09-18', 7),
           (date '2026-09-19', date '2026-10-18', 11)
), counts AS (
    SELECT e.period_start, e.period_end, e.rows_expected,
           count(r.source_record_id) AS stored_rows,
           count(DISTINCT t.statement_uuid) FILTER (WHERE t.status = 'COMPLETED') AS originals,
           count(DISTINCT t.statement_uuid) FILTER (WHERE t.status = 'DUPLICATE') AS copies,
           count(r.source_record_id) FILTER (WHERE t.duplicate_of IS NOT NULL) AS duplicate_rows
    FROM expected e
    LEFT JOIN source.bookkeeper_tracker t
      ON t.statement_period_start = e.period_start AND t.statement_period_end = e.period_end
     AND t.institution_code = 'sbi_credit_card'
    LEFT JOIN source.source_tracker r USING (statement_uuid)
    GROUP BY e.period_start, e.period_end, e.rows_expected
)
SELECT *, CASE WHEN stored_rows = rows_expected AND duplicate_rows = 0
                    AND originals = 1 AND copies = 1
               THEN 'MATCH' ELSE 'REVIEW' END AS result
FROM counts ORDER BY period_start;

