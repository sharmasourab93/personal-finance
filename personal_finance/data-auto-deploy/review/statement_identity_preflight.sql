-- Read-only. Run on the current schema BEFORE 0008.
-- The single-queue primary key must not merge historical messages.
SELECT count(DISTINCT queue_arn) AS queues,
       count(*) - count(DISTINCT sqs_message_id) AS message_id_collisions
FROM source.bookkeeper_messages;

-- Review the full set of completed statements that would share a filename.
-- Identity here is the normalized basename inside one bucket. Different
-- contents under the same name need review before the migration can proceed.
WITH statements AS (
    SELECT t.statement_uuid, t.s3_bucket,
           lower(btrim(regexp_replace(t.s3_key, '^.*/', ''))) AS filename,
           t.institution_code, t.statement_type, t.statement_period_start,
           t.statement_period_end, t.statement_metadata, t.completed_at,
           count(r.source_record_id) AS row_count,
           jsonb_agg(jsonb_build_array(
                         r.raw_fields - 'source_uri',
                         to_jsonb(r) - ARRAY['source_record_id','statement_uuid','ingested_at','raw_fields']
                     ) ORDER BY r.source_row_locator::integer)
               FILTER (WHERE r.source_record_id IS NOT NULL) AS contents
    FROM source.bookkeeper_tracker t
    LEFT JOIN source.source_tracker r USING (statement_uuid)
    WHERE t.status = 'COMPLETED'
    GROUP BY t.statement_uuid
)
SELECT a.statement_uuid AS original_uuid, b.statement_uuid AS copy_uuid,
       a.institution_code, a.statement_period_start, a.statement_period_end,
       a.row_count AS original_rows, b.row_count AS copy_rows,
       CASE WHEN a.row_count > 0 AND a.contents = b.contents
             AND a.institution_code = b.institution_code
             AND a.statement_type = b.statement_type
             AND a.statement_period_start IS NOT DISTINCT FROM b.statement_period_start
             AND a.statement_period_end IS NOT DISTINCT FROM b.statement_period_end
             AND a.statement_metadata IS NOT DISTINCT FROM b.statement_metadata
            THEN 'MATCH' ELSE 'REVIEW' END AS comparison
FROM statements a JOIN statements b
  ON a.s3_bucket = b.s3_bucket AND a.filename = b.filename
 AND (a.completed_at, a.statement_uuid) < (b.completed_at, b.statement_uuid)
ORDER BY a.statement_period_start, a.statement_uuid;

