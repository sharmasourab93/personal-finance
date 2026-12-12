"""Register email metadata and export statement PDFs or transaction JSON.

``lambda_handler`` dispatches to the use cases built by ``execution_context``.
``email_discovery`` scans watched labels, registers each matching message,
and advances its checkpoint after a successful scan. ``email_extraction``
handles transaction inserts and records the outcome of each export.
The Lambda reuses its DynamoDB client across invocations.

``core`` defines contracts, shared models, secret resolution, and routing.
The provider, DynamoDB, S3, and ``file_processor`` adapters can also be
used independently. The composition root injects them into the use cases.
Exports use the configured bucket and the selected label's ``s3_prefix``
from the statement settings parameter. Only PDFs use the label's password.

Transaction JSON
----------------
Extraction confirms attachment presence from the message. Attachment-free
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
its legacy fallback. Extraction also uses ``EMAIL_TRANSACTIONS_STREAM_ARN``,
``STATEMENT_PASSWORDS_REFERENCE``, and ``EMAIL_EXTRACTION_BUCKET``.

Discovery handles the ``EMAIL_DISCOVERY`` event and optionally accepts an
exact label name. Pass ``"has_attachment": true`` to register only messages
with a PDF attachment. Omit it or pass ``false`` for normal discovery.
An unprocessed label starts without a timestamp cutoff. Subsequent scans
revisit the timestamp boundary and use conditional inserts to preserve
existing records. All-message discovery uses ``Processed`` and
``max_timestamp``. PDF-only discovery uses ``PdfProcessed`` and
``pdf_max_timestamp``. Reset the relevant processed flag to revisit older
messages. For labels previously scanned in PDF-only mode with the shared
checkpoint, reset ``Processed`` once to backfill older non-PDF messages.

Standalone Gmail reads are available through ``GmailReader.from_environment``
or the ``email_reader.gmail.local`` command. The local reader takes
``GMAIL_LABEL`` and an optional ``GMAIL_MESSAGE_ID`` plus query and attachment
filters. Its page size controls requests while the iterator reads all pages.
"""
