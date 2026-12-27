-- Store email alerts apart from confirmed statement postings.
CREATE TABLE source.transaction_notifications (
    notification_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid NOT NULL UNIQUE
        REFERENCES source.bookkeeper_tracker (statement_uuid),
    message_key text NOT NULL UNIQUE CHECK (message_key ~ '^[0-9a-f]{64}$'),
    schema_version integer NOT NULL CHECK (schema_version = 3),
    provider text NOT NULL CHECK (btrim(provider) <> ''),
    message_id text NOT NULL CHECK (btrim(message_id) <> ''),
    thread_id text NOT NULL CHECK (btrim(thread_id) <> ''),
    selected_label text NOT NULL CHECK (btrim(selected_label) <> ''),
    received_at timestamptz NOT NULL,
    processed_at timestamptz NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,

    -- The 16 version 3 body fields, under their JSON names.
    transaction_date date NOT NULL,
    posted_date date,
    value_date date,
    description text NOT NULL CHECK (btrim(description) <> ''),
    direction text NOT NULL CHECK (direction IN ('credit', 'debit')),
    amount numeric NOT NULL CHECK (amount >= 0 AND amount < 'Infinity'::numeric),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    reward_points bigint,
    source_comments text,
    institution_code text NOT NULL CHECK (btrim(institution_code) <> ''),
    statement_type text NOT NULL
        CHECK (statement_type IN ('bank_account', 'credit_card')),
    account_reference text,
    reference_number text,
    running_balance numeric
        CHECK (running_balance > '-Infinity'::numeric AND running_balance < 'Infinity'::numeric),
    transaction_time time without time zone,
    source_page_number integer CHECK (source_page_number IS NULL),

    -- Set by a later matching process, never by ingestion.
    verification_status text NOT NULL DEFAULT 'PROVISIONAL'
        CHECK (verification_status IN ('PROVISIONAL', 'MATCHED', 'REVIEW')),
    matched_source_record_id bigint
        REFERENCES source.source_tracker (source_record_id),
    match_method text CHECK (btrim(match_method) <> ''),
    verified_at timestamptz,
    CONSTRAINT transaction_notifications_match_check CHECK (
        CASE WHEN verification_status = 'MATCHED'
            THEN num_nulls(matched_source_record_id, match_method, verified_at) = 0
            ELSE num_nonnulls(matched_source_record_id, match_method, verified_at) = 0
        END
    )
);

COMMENT ON TABLE source.transaction_notifications IS
    'One row per email alert. Provisional evidence, not a confirmed posting. Exclude from confirmed totals.';
COMMENT ON COLUMN source.transaction_notifications.document_id IS
    'First saved S3 revision of the alert. Later copies are DUPLICATE tracker rows pointing to it.';
COMMENT ON COLUMN source.transaction_notifications.message_key IS
    'Filename stem set by Email Reader. SHA-256 of the connection and message IDs.';
COMMENT ON COLUMN source.transaction_notifications.reference_number IS
    'Institution-provided reference. May repeat.';
