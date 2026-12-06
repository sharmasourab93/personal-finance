"""Provider-extensible email discovery and unprotected-PDF extraction.

Architecture:
  lambda_handler -> execution_context -> EmailDiscovery / EmailExtraction
  use cases -> shared interfaces and models in email_reader.core
  adapters -> GmailReader, DynamoDBApi, S3Api, PdfProcessor

For local Gmail metadata reads without AWS, run python -m email_reader.gmail.local
with the Gmail OAuth environment variables and GMAIL_LABEL described below.

EmailReaderRegistry selects a provider strategy using Connection.provider. Readers
return DiscoveredEmail, EmailMessage and EmailAttachment values; raw provider API
responses never enter the application services. Implement the EmailReader port,
register an instance and supply its routing rules to add another provider. No
discovery/extraction edits, inheritance tree or service locator is required.

lambda_handler initializes the execution-role DynamoDB SDK client, DynamoDBApi
and DynamoDBEmailRepository outside the handler, once per execution environment.
Each invocation passes the shared repository to build_execution_context, which
injects the same instance into both use cases. Other application adapters and
secret resolution remain invocation-scoped. The composition resolves Gmail
credentials through a Lambda-owned loader; the Gmail package has no repository,
SSM or storage dependencies. compose_execution_context accepts replacement adapters
without creating clients. Lambda also accepts an explicitly composed execution
context via its optional execution keyword for non-AWS callers.

S3Api accepts an S3 client and PdfValidator; it has no provider, configuration or
routing knowledge. PdfProcessor accepts bytes/passwords and performs no I/O beyond
in-memory PDF processing. DynamoDBApi owns real schema-independent item operations
using an injected low-level client; callers supply table names, keys, conditions
and query expressions. It serializes native Python values, preserves Decimal
numbers on reads, and reports sanitized errors including conditional conflicts.
DynamoDBEmailRepository owns the separate application item mappings and stream
decoder; these intentionally raise until the physical persistence contract exists.

Default runtime settings:
  GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN: resolved OAuth values.
  GMAIL_CREDENTIALS_JSON: alternative JSON containing all three OAuth values.
  GMAIL_CREDENTIALS_REFERENCE: optional SSM name for a JSON OAuth parameter.
  GMAIL_CONNECTION_ID: account binding for shared environment credentials/references
    (default: default). Other accounts must supply their own connection credentials.
  GMAIL_LABEL_CONFIG: required JSON object string containing the label parameters.
    Supply the resolved value through the environment, including when stored in SSM.
    This setting accepts neither a file path nor an SSM parameter name. There is no
    automatic file fallback. gmail/config/gmail_labels.json is a reference example.
  DYNAMODB_TABLE_NAME: reserved for the future application repository mapping.
  S3_BUCKET_NAME, S3_METADATA_PREFIX, S3_PROCESSED_PREFIX: required routing settings.

For example, set GMAIL_LABEL_CONFIG to the entire value:
  {"Bank/HDFC/ACStatements":{"source":"HDFC","document_type":"BANK_STATEMENT","folder":"bank/hdfc/account"}}
The application validates this parameter without logging its contents. SSM-to-env
resolution belongs to the caller/deployment; this setting performs no SSM lookup.
gmail.local reads GMAIL_LABEL independently of GMAIL_LABEL_CONFIG.
It requires GMAIL_LABEL in both modes. GMAIL_MESSAGE_ID selects a single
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
Unread status does not represent a time checkpoint. Lambda discovery continues
to use its stored historyId rather than the local inspection filter settings.

Discovery events require event_type=EMAIL_DISCOVERY, one explicit label string,
and connection_id or connection_ids. For example:
  {"event_type":"EMAIL_DISCOVERY","connection_id":"local-gmail","label":"Bank/ICICI"}
Configuration may define several labels, but it never selects scan targets or
causes a loop over them. Each Gmail call reads only the requested label, including
its History API requests. Checkpoints are stored per connection and selected label.
A normalized connection requires user_id, connection_id and
provider (gmail for the current adapter). OAuth credentials may be injected or
referenced through SSM. Google installed/web client JSON
also requires an authorized account refresh_token alongside the client fields.

Secret references select parameter/parameter_env for one JSON-object parameter,
or path/path_env for a hierarchy of individual password parameters. For example,
password_reference={"path_env": "PDF_PASSWORDS_PATH"} reads an SSM hierarchy path
from that Lambda environment variable. Relative names under the hierarchy map to
password_alias (default selected label name), preserving slash separators/case.
Use SecureString parameters; the resolver always requests WithDecryption=True.
Only encrypted PDFs require password lookup. Lambda resolves SSM names/paths;
standalone Gmail authentication accepts already-resolved environment values.
Password values never enter metadata, logs or source code.

DocumentRouter owns label precedence (lower priority, then lexical name), path
construction and content-versioned metadata keys. Registered PDF destination
snapshots survive routing configuration changes on retries. Keep metadata and
processed prefixes disjoint; the processed prefix must match the existing PDF
notification filter. A newly added label starts with its own absent checkpoint;
existing labels retain their cursors. A reset rescans only the selected label.
Single-label discovery uses the explicitly selected label as its route. If an
email is encountered later under another label, registration preserves its first
saved destination and processing status rather than creating a duplicate.

Stream failures raise for whole-batch retry. The deferred persistence adapter must
provide atomic registration/claims, abandoned-attempt recovery, ownership-aware
terminal writes, conditional checkpoints and irrelevant-update stream filtering.
Label-insert stream decoding remains deferred with the DynamoDB item contract;
the existing DynamoDB Stream route continues to extract registered email records.
"""
