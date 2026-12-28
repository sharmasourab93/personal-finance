-- Identify investment documents by what they are, not by filename. The key is
-- a hash made by the reader from the account and the period or note number.
-- Bank and card statements leave it NULL and keep the filename check. Apply
-- before deploying a BookKeeper reader that sets it. The current BookKeeper
-- keeps working, because the five-argument prepare_statement remains.
ALTER TABLE source.bookkeeper_tracker
    ADD COLUMN document_key text CHECK (document_key ~ '^[0-9a-f]{64}$');

COMMENT ON COLUMN source.bookkeeper_tracker.document_key IS
    'SHA-256 identity of an investment document. NULL when the filename identifies the statement.';

CREATE UNIQUE INDEX bookkeeper_active_document_key
    ON source.bookkeeper_tracker (s3_bucket, document_key)
    WHERE status = 'COMPLETED' AND document_key IS NOT NULL;

-- A keyed document can share its filename with any other document. Every row
-- is unkeyed at this point, so the narrower index covers the same rows.
DROP INDEX source.bookkeeper_active_filename;
CREATE UNIQUE INDEX bookkeeper_active_filename
    ON source.bookkeeper_tracker (s3_bucket, statement_file_name)
    WHERE status = 'COMPLETED' AND document_key IS NULL;

-- The rules of 0008, with the document key in place of the filename when the
-- document has one. Lock the identities in the same order as before.
CREATE FUNCTION source.prepare_statement(
    p_id uuid, p_token uuid, p_fingerprint text, p_pdf text, p_metadata jsonb,
    p_document_key text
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
    IF p_document_key IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(4, hashtext(p_document_key));
    END IF;
    IF candidate.lease_expires_at <= clock_timestamp() THEN RETURN 'LOST'; END IF;

    SELECT * INTO original FROM source.bookkeeper_tracker
    WHERE s3_bucket = candidate.s3_bucket AND status = 'COMPLETED'
      AND (document_key = p_document_key
           OR (p_document_key IS NULL AND document_key IS NULL
               AND statement_file_name = candidate.statement_file_name)
           OR statement_fingerprint = p_fingerprint OR pdf_sha256 = p_pdf)
    ORDER BY (document_key IS NOT DISTINCT FROM p_document_key
              AND (p_document_key IS NOT NULL
                   OR statement_file_name = candidate.statement_file_name)) DESC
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
            document_key = p_document_key,
            claim_token = NULL, lease_expires_at = NULL, error_code = NULL,
            completed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
        WHERE statement_uuid = p_id;
        RETURN 'DUPLICATE';
    END IF;

    UPDATE source.bookkeeper_tracker
    SET statement_fingerprint = p_fingerprint, pdf_sha256 = p_pdf,
        document_key = p_document_key
    WHERE statement_uuid = p_id;
    RETURN 'INSERT';
END;
$$;

REVOKE ALL ON FUNCTION source.prepare_statement(uuid, uuid, text, text, jsonb, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION source.prepare_statement(uuid, uuid, text, text, jsonb, text) TO bookkeeper_writer;

-- Keep one set of rules. Replacing the function keeps its permissions.
CREATE OR REPLACE FUNCTION source.prepare_statement(
    p_id uuid, p_token uuid, p_fingerprint text, p_pdf text, p_metadata jsonb
) RETURNS text LANGUAGE sql AS $$
    SELECT source.prepare_statement(
        p_id, p_token, p_fingerprint, p_pdf, p_metadata, NULL::text
    );
$$;
