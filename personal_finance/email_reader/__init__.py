"""Register email metadata and export statement PDFs or transaction JSON.

``lambda_handler`` dispatches discovery and extraction through the use cases
built by ``execution_context``.
``email_discovery`` scans watched labels, registers each matching message,
and advances its checkpoint after a successful scan. ``email_extraction``
records the outcome of each export. The transaction stream enqueues one task
per insert. SQS invokes the same Lambda to extract the registered message.
The Lambda reuses its DynamoDB client across invocations.

``core`` defines contracts, shared models, secret resolution, and routing.
The provider, DynamoDB, S3, and ``file_processor`` adapters can also be
used independently. The composition root injects them into the use cases.
Exports use the configured bucket and the selected label's ``s3_prefix``. It
comes from ``s3_path`` in the label table, or from the statement settings
parameter while the row has none. Only PDFs use the label's password, which
stays in that parameter.

Notification JSON
-----------------
Rows with ``processing_type`` set to ``NOTIFICATION`` export one version 3
document. Its ``body`` holds 16 validated transaction fields and no message
text. ``file_processor.notification_processor`` has one template per label.
The key is ``<s3_prefix>/transactions/<YYYY>/<MMM>/<message-key>.json``, with
the month taken from ``received_at_local``. That value uses the runtime's
timezone, so Lambda needs ``TZ`` set to file by local month. A recognized
non-transaction message is saved as ``EXCLUDED`` with a fixed
``exclusion_reason``. Unknown layouts are saved as ``FAILED``.

Legacy transaction JSON
-----------------------
Rows without ``processing_type`` keep the version 1 export. Attachment-free
messages, including those with embedded logos, are exported as UTF-8 JSON
to ``<s3_prefix>/transactions/<YYYY>/<MMM>/<message-key>.json``. Version 1
contains ``schema_version``, ``message_id``, ``from``, ``to`` (a list),
``subject``, ``received_at``, ``processed_at``, and ``body``. Timestamps
are in UTC. The year and English month abbreviation come from the time
of the first export attempt, saved with the destination before uploading.
Retries reuse that reservation. Extraction records the S3 object and sets
``COMPLETED`` after the object is stored. Existing ``NO_PDF`` outcomes stay
final. As with PDF exports, the configured route must be writable by Lambda.

Runtime configuration
---------------------
``GMAIL_CONNECTION_ID`` binds the configured account. Gmail credentials
come from ``GMAIL_CREDENTIALS_REFERENCE`` or the local OAuth environment
settings. Discovery reads ``DYNAMODB_LABELS_TABLE_NAME`` and writes to
``DYNAMODB_EMAIL_TRANSACTIONS_TABLE_NAME``, with ``DYNAMODB_TABLE_NAME`` as
its legacy fallback. Stream dispatch uses ``EMAIL_TRANSACTIONS_STREAM_ARN``
and ``EMAIL_EXTRACTION_QUEUE_URL``. The extraction worker validates
``EMAIL_EXTRACTION_QUEUE_ARN`` and uses ``STATEMENT_PASSWORDS_REFERENCE``
and ``EMAIL_EXTRACTION_BUCKET`` for export.

Extraction retries
------------------
An extraction task contains the ``EMAIL_EXTRACTION`` marker and the
connection and message IDs. Tasks without the marker still work. SQS moves
tasks that exhaust the work queue's receive limit to the extraction DLQ.
The handler reports both retryable errors and persisted ``FAILED`` outcomes
as failed tasks. After correcting the cause, use **Start DLQ redrive** on
the extraction DLQ to return tasks to the work queue. The operator needs
SQS redrive permissions on that queue pair. Stream dispatch and asynchronous
invocation failures continue to use the original Email Reader DLQ.

Discovery handles the ``EMAIL_DISCOVERY`` event and optionally accepts an
exact label name. ``has_attachment`` is required. ``true`` scans labels with
``is_pdf`` for messages with a PDF. ``false`` scans labels with
``is_email_notif`` and a template, and leaves out messages with a PDF. Both
flags must be Booleans. A child label wins over its parent for notifications.
An unprocessed label starts without a timestamp cutoff. Subsequent scans
revisit the timestamp boundary and use conditional inserts to preserve
existing records. Notification discovery uses ``Processed`` and
``max_timestamp``. PDF-only discovery uses ``PdfProcessed`` and
``pdf_max_timestamp``. Reset the relevant processed flag to revisit older
messages. For labels previously scanned in PDF-only mode with the shared
checkpoint, reset ``Processed`` once to backfill older non-PDF messages.

Standalone Gmail reads are available through ``GmailReader.from_environment``
or the ``email_reader.gmail.local`` command. The local reader takes
``GMAIL_LABEL`` and an optional ``GMAIL_MESSAGE_ID`` plus query and attachment
filters. Its page size controls requests while the iterator reads all pages.
"""
