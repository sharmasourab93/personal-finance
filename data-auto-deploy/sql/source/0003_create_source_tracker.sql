CREATE TABLE source_tracker (
    source_record_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    statement_uuid uuid NOT NULL REFERENCES bookkeeper_tracker (statement_uuid),
    source_row_locator text NOT NULL,
    transaction_hash text,
    transaction_date date NOT NULL,
    posted_date date,
    description text NOT NULL,
    direction text NOT NULL CHECK (direction IN ('credit', 'debit', 'investment', 'unknown')),
    amount numeric NOT NULL CHECK (amount >= 0 AND amount < 'Infinity'::numeric),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    reward_points bigint,
    source_comments text,
    institution_code text NOT NULL,
    statement_type text NOT NULL,
    account_reference text,
    raw_fields jsonb NOT NULL CHECK (jsonb_typeof(raw_fields) = 'object'),
    ingested_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (statement_uuid, source_row_locator)
);

CREATE INDEX source_tracker_institution_type_date_idx
    ON source_tracker (institution_code, statement_type, transaction_date);

CREATE INDEX source_tracker_transaction_hash_idx
    ON source_tracker (transaction_hash) WHERE transaction_hash IS NOT NULL;
