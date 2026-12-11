"""Register email metadata and export statement PDFs.

``lambda_handler`` dispatches to the use cases built by ``execution_context``.
``email_discovery`` scans watched labels, registers each matching message,
and advances its checkpoint after a successful scan. ``email_extraction``
handles transaction inserts and records the outcome of exporting each PDF.
The Lambda reuses its DynamoDB client across invocations.

``core`` defines contracts, shared models, secret resolution, and routing.
The provider, DynamoDB, S3, and PDF adapters can also be used independently.
The composition root injects them into the use cases. PDFs use the bucket
from the execution environment and the key prefix and password resolved
for the selected label in the statement settings parameter.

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
existing records. Reset a label's processed flag to revisit older messages
after broadening a filtered scan or tagging older messages.

Standalone Gmail reads are available through ``GmailReader.from_environment``
or the ``email_reader.gmail.local`` command. The local reader takes
``GMAIL_LABEL`` and an optional ``GMAIL_MESSAGE_ID`` plus query and attachment
filters. Its page size controls requests while the iterator reads all pages.
"""
