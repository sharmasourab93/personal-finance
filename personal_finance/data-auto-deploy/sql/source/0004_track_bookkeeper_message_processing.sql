ALTER TABLE source.bookkeeper_messages
    ADD COLUMN processing_status text NOT NULL DEFAULT 'RECEIVED'
        CHECK (
            processing_status IN (
                'RECEIVED', 'IN_PROGRESS', 'COMPLETED', 'RETRYABLE_FAILED', 'FAILED'
            )
        ),
    ADD COLUMN processing_token uuid,
    ADD COLUMN completed_at timestamptz,
    ADD CONSTRAINT bookkeeper_messages_processing_token_check
        CHECK ((processing_status = 'IN_PROGRESS') = (processing_token IS NOT NULL)),
    ADD CONSTRAINT bookkeeper_messages_completed_at_check
        CHECK ((processing_status = 'COMPLETED') = (completed_at IS NOT NULL));
