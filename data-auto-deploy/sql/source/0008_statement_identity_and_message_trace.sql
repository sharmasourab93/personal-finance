-- Deploy with the single-queue consumer paused. The runner wraps this file
-- in one transaction. Conflicting message IDs or ambiguous history abort it.
ALTER TABLE source.bookkeeper_messages
    ADD COLUMN raw_sqs jsonb,
    ADD COLUMN statement_revisions jsonb
        CHECK (jsonb_typeof(statement_revisions) = 'array'),
    DROP CONSTRAINT bookkeeper_messages_pkey,
    ADD PRIMARY KEY (sqs_message_id),
    ALTER COLUMN queue_arn DROP NOT NULL;

COMMENT ON COLUMN source.bookkeeper_messages.queue_arn IS
    'Retained for historical receipts. New single-queue receipts use sqs_message_id alone.';
COMMENT ON COLUMN source.bookkeeper_messages.raw_sqs IS
    'Original S3 notification body. Historical deliveries without a captured body remain NULL.';
COMMENT ON COLUMN source.bookkeeper_messages.statement_revisions IS
    'Decoded S3 identities in notification order. Join by bucket, key and version, then follow duplicate_of.';

ALTER TABLE source.bookkeeper_tracker
    ADD COLUMN statement_file_name text GENERATED ALWAYS AS
        (lower(btrim(regexp_replace(s3_key, '^.*/', '')))) STORED,
    ADD COLUMN statement_fingerprint text
        CHECK (statement_fingerprint ~ '^[0-9a-f]{64}$'),
    ADD COLUMN pdf_sha256 text CHECK (pdf_sha256 ~ '^[0-9a-f]{64}$'),
    ADD COLUMN duplicate_of uuid REFERENCES source.bookkeeper_tracker(statement_uuid),
    DROP CONSTRAINT bookkeeper_tracker_status_check,
    ADD CONSTRAINT bookkeeper_tracker_status_check CHECK (
        status IN ('RECEIVED', 'IN_PROGRESS', 'COMPLETED', 'RETRYABLE_FAILED', 'FAILED', 'DUPLICATE')
    ),
    ADD CONSTRAINT bookkeeper_duplicate_check CHECK (
        (status = 'DUPLICATE') = (duplicate_of IS NOT NULL)
        AND duplicate_of IS DISTINCT FROM statement_uuid
    );

COMMENT ON COLUMN source.bookkeeper_tracker.statement_fingerprint IS
    'SHA-256 of ordered transaction hashes and supplemental posting fields, including repeated rows. Empty statements use PDF identity only.';

-- Match the writer exactly. Never infer a PDF checksum from extracted data.
WITH fingerprints AS (
    SELECT statement_uuid,
           encode(sha256(convert_to(string_agg(
               transaction_hash || '|' || coalesce(raw_fields->>'posted_date', '') ||
               '|' || coalesce(raw_fields->>'reward_points', '') ||
               '|' || coalesce(raw_fields->'metadata'->>'balance', '') ||
               '|' || coalesce(raw_fields->'metadata'->>'value_date', '') ||
               '|' || coalesce(raw_fields->'metadata'->>'transaction_time', '') || chr(10), ''
               ORDER BY source_row_locator::integer), 'UTF8')), 'hex') AS digest
    FROM source.source_tracker
    GROUP BY statement_uuid
    HAVING bool_and(coalesce(transaction_hash ~ '^[0-9a-f]{64}$', false))
)
UPDATE source.bookkeeper_tracker t SET statement_fingerprint = f.digest
FROM fingerprints f
WHERE t.statement_uuid = f.statement_uuid AND t.status = 'COMPLETED';

-- Classify exact copies only. Physical cleanup is a separate, manifest-bound
-- maintenance operation. Keep ingestion paused until it has been verified.
WITH candidates AS (
    SELECT t.statement_uuid, t.completed_at, t.s3_bucket, t.statement_fingerprint,
           t.institution_code, t.statement_type, t.statement_period_start,
           t.statement_period_end, t.statement_metadata,
           jsonb_agg(jsonb_build_array(
                         r.raw_fields - 'source_uri',
                         to_jsonb(r) - ARRAY['source_record_id','statement_uuid','ingested_at','raw_fields']
                     )
                     ORDER BY r.source_row_locator::integer) AS contents
    FROM source.bookkeeper_tracker t
    JOIN source.source_tracker r USING (statement_uuid)
    WHERE t.status = 'COMPLETED' AND t.statement_fingerprint IS NOT NULL
    GROUP BY t.statement_uuid
), ranked AS (
    SELECT statement_uuid, first_value(statement_uuid) OVER (
        PARTITION BY s3_bucket, statement_fingerprint, institution_code,
                     statement_type, statement_period_start, statement_period_end,
                     statement_metadata, contents
        ORDER BY completed_at, statement_uuid
    ) AS original
    FROM candidates
)
UPDATE source.bookkeeper_tracker t
SET status = 'DUPLICATE', duplicate_of = r.original
FROM ranked r
WHERE r.statement_uuid = t.statement_uuid AND r.original <> t.statement_uuid;

CREATE UNIQUE INDEX bookkeeper_active_filename
    ON source.bookkeeper_tracker (s3_bucket, statement_file_name)
    WHERE status = 'COMPLETED';
CREATE UNIQUE INDEX bookkeeper_active_fingerprint
    ON source.bookkeeper_tracker (s3_bucket, statement_fingerprint)
    WHERE status = 'COMPLETED' AND statement_fingerprint IS NOT NULL;
CREATE UNIQUE INDEX bookkeeper_active_pdf
    ON source.bookkeeper_tracker (s3_bucket, pdf_sha256)
    WHERE status = 'COMPLETED' AND pdf_sha256 IS NOT NULL;

-- Lock the parent so an insert cannot race a duplicate decision.
CREATE FUNCTION source.guard_source_statement() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM source.bookkeeper_tracker
    WHERE statement_uuid = NEW.statement_uuid AND status <> 'DUPLICATE'
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Source posting requires a non-duplicate statement';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER source_statement_guard
BEFORE INSERT OR UPDATE OF statement_uuid ON source.source_tracker
FOR EACH ROW EXECUTE FUNCTION source.guard_source_statement();

-- Called inside the same transaction that inserts rows and completes the
-- claim. Lock the identities in a fixed order before checking for a winner.
-- The unique indexes remain the final guard against concurrent writers.
CREATE FUNCTION source.prepare_statement(
    p_id uuid, p_token uuid, p_fingerprint text, p_pdf text, p_metadata jsonb
) RETURNS text LANGUAGE plpgsql AS $$
DECLARE
    candidate source.bookkeeper_tracker%ROWTYPE;
    original source.bookkeeper_tracker%ROWTYPE;
BEGIN
    SELECT * INTO candidate FROM source.bookkeeper_tracker
    WHERE statement_uuid = p_id AND claim_token = p_token
      AND status = 'IN_PROGRESS' AND lease_expires_at > clock_timestamp()
    FOR UPDATE;
    IF NOT FOUND THEN RETURN 'LOST'; END IF;

    PERFORM pg_advisory_xact_lock(1, hashtext(candidate.statement_file_name));
    IF p_fingerprint IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(2, hashtext(p_fingerprint));
    END IF;
    IF p_pdf IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(3, hashtext(p_pdf));
    END IF;
    IF candidate.lease_expires_at <= clock_timestamp() THEN RETURN 'LOST'; END IF;

    SELECT * INTO original FROM source.bookkeeper_tracker
    WHERE s3_bucket = candidate.s3_bucket AND status = 'COMPLETED'
      AND (statement_file_name = candidate.statement_file_name
           OR statement_fingerprint = p_fingerprint OR pdf_sha256 = p_pdf)
    ORDER BY (statement_file_name = candidate.statement_file_name) DESC
    LIMIT 1;

    IF FOUND THEN
        -- Never guess which revision should replace an existing statement.
        IF (original.pdf_sha256 = p_pdf) IS NOT TRUE AND
           ((original.statement_fingerprint = p_fingerprint) IS NOT TRUE
            OR original.statement_metadata IS DISTINCT FROM p_metadata) THEN
            RETURN 'CONFLICT';
        END IF;
        UPDATE source.bookkeeper_tracker
        SET status = 'DUPLICATE', duplicate_of = original.statement_uuid,
            statement_fingerprint = p_fingerprint, pdf_sha256 = p_pdf,
            claim_token = NULL, lease_expires_at = NULL, error_code = NULL,
            completed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
        WHERE statement_uuid = p_id;
        RETURN 'DUPLICATE';
    END IF;

    UPDATE source.bookkeeper_tracker
    SET statement_fingerprint = p_fingerprint, pdf_sha256 = p_pdf
    WHERE statement_uuid = p_id;
    RETURN 'INSERT';
END;
$$;

REVOKE ALL ON FUNCTION source.prepare_statement(uuid, uuid, text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION source.prepare_statement(uuid, uuid, text, text, jsonb) TO bookkeeper_writer;
