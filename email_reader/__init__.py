"""Discover Gmail messages by watched labels and store their metadata in DynamoDB.

Architecture:
  lambda_handler -> execution_context -> EmailDiscovery
  discovery adapters -> GmailReader, EmailReaderDynamoDBApi

Use GmailReader.from_environment() for standalone Gmail reads.

Lambda initializes and reuses the DynamoDB client across warm invocations.
Each invocation assembles Gmail discovery around the shared DynamoDB adapter.
Gmail credentials are loaded from environment values or an SSM reference.

S3Api accepts an S3 client and PdfValidator; it has no provider, configuration or
routing knowledge. PdfProcessor accepts bytes/passwords and performs no I/O beyond
in-memory PDF processing. DynamoDBApi owns real schema-independent item operations
using an injected low-level client; callers supply table names, keys, conditions
and query expressions. It serializes native Python values, preserves Decimal
numbers on reads, and reports sanitized errors including conditional conflicts.

Default runtime settings:
  GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN: resolved OAuth values.
  GMAIL_CREDENTIALS_JSON: alternative JSON containing all three OAuth values.
  GMAIL_CREDENTIALS_REFERENCE: optional SSM name for a JSON OAuth parameter.
  GMAIL_CONNECTION_ID: account binding for shared environment credentials/references
    (default: default). Other accounts must supply their own connection credentials.
  DYNAMODB_LABELS_TABLE_NAME: watched labels table for metadata discovery.
  DYNAMODB_EMAIL_TRANSACTIONS_TABLE_NAME: destination table for discovered emails.
    Discovery also accepts DYNAMODB_TABLE_NAME as a fallback for this table.

The optional local Gmail runner uses GMAIL_LABEL. GMAIL_MESSAGE_ID selects a single
message within that label; omit it to retrieve all matching pages as a plain list.
GMAIL_USER_ID defaults to sourab until user resolution is introduced. Both reader
get_message/get_list responses use the shared flat_message_response decorator.
Each record includes method, processed_timestamp, user/connection/label context,
headers, identifiers, received times, is_read and verified has_attachments. The
response excludes MIME bodies, attachment references and attachment bytes.
Summary fields use a message-specific MIME projection rather than a label-wide
attachment search. The projection excludes all body/data and uses four depths
(4/8/16/32), with SDK retries bounded separately. Unresolved structure raises
message_structure_too_deep.
Label membership and read/attachment flags come from the same response; explicit
filters are rechecked before a message enters a returned list.
received_at_local uses the runtime timezone; processed_timestamp is always UTC.
gmail.local accepts GMAIL_UNREAD_ONLY, GMAIL_ATTACHMENTS_ONLY and
GMAIL_EXCLUDE_ATTACHMENTS as true/false values (all default false). The attachment
flags may both be false, but must never both be true. The unread flag combines
with either valid attachment selection and any GMAIL_QUERY. False attachment
flags add no restriction; an explicit query can still filter attachment status.
GmailReader.list_messages returns one page; iter_messages yields ID references
from all matching pages. Without an unread filter, both read states are eligible.
GmailReader.get_list consumes those pages internally and returns flat records;
max_results/GMAIL_MAX_RESULTS controls page size, not a total result limit. The
local runner rejects GMAIL_PAGE_TOKEN; low-level callers can still manage pages.
Metadata discovery runs for {"event_type":"EMAIL_DISCOVERY"} and processes the
configured Gmail connection's watched labels. An optional label field narrows
the run to that exact watched label name. Labels use (connection_id, label_id)
as their key, with a Gmail label ID, Label_Name, and optional Processed (default
false) and max_timestamp. An unprocessed label or one without a timestamp is
read in full. Later runs use max_timestamp in Unix milliseconds for that label,
revisiting the boundary and using conditional inserts to avoid duplicate records.
Omit max_timestamp until it is known. Checkpoints advance once a label has been
read and its records written. Transactions use (connection_id, message_id) as
their key and include Gmail internal_date_ms. Discovery also stores
received_at_utc and received_at_local as ISO 8601 strings with millisecond
precision. The local value uses the runtime timezone. The original received_at
field remains a UTC alias. Discovery sets processed_timestamp in UTC when it
prepares a new transaction for insertion.

A timestamp cutoff looks for recent arrivals. On an already processed label it
will skip older messages that were newly tagged. To re-read the entire label,
reset its Processed flag.

Discovery's conditional inserts preserve an existing transaction when a message
is encountered under another label.
"""
