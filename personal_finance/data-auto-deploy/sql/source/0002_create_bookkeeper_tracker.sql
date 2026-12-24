CREATE TABLE bookkeeper_tracker (
    statement_uuid uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    s3_bucket text NOT NULL,
    s3_key text NOT NULL,
    s3_version_id text NOT NULL,
    status text NOT NULL DEFAULT 'RECEIVED'
        CHECK (status IN ('RECEIVED', 'IN_PROGRESS', 'COMPLETED', 'RETRYABLE_FAILED', 'FAILED')),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    claim_token uuid,
    lease_expires_at timestamptz,
    first_seen_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at timestamptz,
    parser_version text,
    error_code text,
    UNIQUE (s3_bucket, s3_key, s3_version_id),
    CHECK (status <> 'IN_PROGRESS' OR (claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)),
    CHECK (status <> 'COMPLETED' OR completed_at IS NOT NULL)
);
