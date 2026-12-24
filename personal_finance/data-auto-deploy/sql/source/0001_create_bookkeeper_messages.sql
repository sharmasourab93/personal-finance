CREATE TABLE bookkeeper_messages (
    queue_arn text NOT NULL,
    sqs_message_id text NOT NULL,
    first_received_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_received_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    receive_count integer NOT NULL DEFAULT 1 CHECK (receive_count > 0),
    validation_status text NOT NULL DEFAULT 'RECEIVED'
        CHECK (validation_status IN ('RECEIVED', 'VALID', 'INVALID')),
    error_code text,
    PRIMARY KEY (queue_arn, sqs_message_id)
);
