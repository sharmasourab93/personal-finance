-- Read-only review after 0008. Every duplicate must have zero source rows
-- after the separately approved reconciliation.
SELECT d.statement_uuid AS copy_uuid, d.duplicate_of AS original_uuid,
       d.institution_code, d.statement_period_start, d.statement_period_end,
       count(r.source_record_id) AS remaining_rows
FROM source.bookkeeper_tracker d
LEFT JOIN source.source_tracker r USING (statement_uuid)
WHERE d.status = 'DUPLICATE'
GROUP BY d.statement_uuid
ORDER BY d.statement_period_start, d.statement_uuid;

-- Decoded identities allow a single message to point at multiple revisions.
-- A NULL link means this revision has not been claimed yet.
SELECT m.sqs_message_id, m.processing_status, t.statement_uuid, t.status,
       coalesce(t.duplicate_of, t.statement_uuid) AS canonical_uuid
FROM source.bookkeeper_messages m
LEFT JOIN LATERAL jsonb_to_recordset(m.statement_revisions)
    AS r(s3_bucket text, s3_key text, s3_version_id text) ON true
LEFT JOIN source.bookkeeper_tracker t
    ON t.s3_bucket = r.s3_bucket AND t.s3_key = r.s3_key
   AND t.s3_version_id = r.s3_version_id;

