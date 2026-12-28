# Email notifications

**Phase 2C. Status: live on dev.** See [all proposals](README.md).

**Revised implementation plan for 26 December 2026.** The target is one
validated version 3 JSON object per eligible financial notification. Email
Reader extracts the transaction. Phase 2C ends after S3 storage and recording
the outcome in DynamoDB. A successful export does not confirm a posting.

**For the next implementation, see [notification ingestion](notification-ingestion.md).**
Phase 2D consumes the [version 3 contract](#version-3-json-contract).
The [notification processor](#1-build-the-notification-processor) and
[acceptance checks](#acceptance-checks) describe the Phase 2C producer.

## Implementation status

Steps 1 to 6 are implemented and checked offline. A read-only review of all
eight alert labels informed the additional layouts below. Regression tests
use synthetic messages. Deployment and replay are separate steps.

| Choice made during implementation | Detail |
|---|---|
| Exclusions | `EXCLUDED` is final. The reason is stored in `exclusion_reason`. |
| Non-PDF attachment | The message is registered, then saved as `FAILED` with `unsupported_notification_attachment`, so it is visible without blocking the label's scan. |
| Label overlap | The child and tie rules apply to notifications only. PDF selection is unchanged. |
| Labels without a template | Skipped with a warning count. An explicit request is rejected. |
| Gmail quota | Registered messages are skipped before any Gmail read. A new alert takes two reads, one of which holds the body in memory to classify its files. The scan is paced to leave quota for extraction, and a limited request waits 60 seconds up to three times. |
| Running balance and reward points | Always null, because no listed template states them. An available balance is not treated as a running balance. |

Resolve these before the pilot, in addition to the
[pilot checklist](#before-an-approved-pilot):

- **Verify exported fields during the pilot.** The read-only check used
  decoded Gmail MIME content with the local reader and JSON composer.
  It simulated registration and route configuration, without writing to
  S3 or DynamoDB. A valid document does not confirm the financial posting.
  Undated Scapia repayments, refunds and HDFC deductions remain review
  cases. Never substitute the receipt date.
- **Check routing for mixed labels.** A bank transfer under the HDFC Update
  label has bank account fields. It still uses the same configured base path
  as every other notification under that label. The same rule applies
  when the ICICI card child label wins for an explicit online savings
  account transfer. Both HDFC routes must agree for shared messages.
- **Scapia add-on card alerts fail as an unknown layout.** Public examples use
  a different sentence and date format, which this guide does not cover.
- **The Lambda template must be deployed with the code.** It sets `TZ` to
  Indian time, which decides the receipt month.
- **Every label row needs both Boolean flags**, including PDF-only labels.

## Scope and starting point

Read [AGENTS.md](../../AGENTS.md) and [the setup guide](../../CONTRIBUTING.md#set-up).
Use Python 3.14, imports rooted at `email_reader`, and the existing offline test
suite. Work in [Email Reader](../../personal_finance/email_reader/) and
[its tests](../../tests/email_reader/). The Gmail adapter selects HTML for
notification reads and retains the legacy preference for plain text on
other reads. PDF handling remains unchanged.

| Area | At handoff | Phase 2C target |
|---|---|---|
| Configuration | Label flags and SSM changes were reported. The loader and publishing script support passwordless pairs. Live settings are unverified. | Verify eligibility, exact routes and write access before rollout. |
| Discovery | False or omitted `has_attachment` starts a general scan. | Require an explicit Boolean. False selects notifications and excludes PDFs. |
| Registration | Conditional insert per connection and message. | Keep the key. Persist the selected route and intended output. |
| Dispatch | DynamoDB Stream → SQS carries the message identity. | Add the extraction marker and accept existing queued tasks. |
| Export | Version 1 stores readable text under the processing month. Version 2 was a reference format with a raw body. | Version 3 replaces the body with 16 fields and uses the local received month. |

Reuse the Lambda, DynamoDB tables, Stream, SQS queue, SSM parameter and bucket.
EventBridge is a possible caller. Scheduling and new infrastructure are out of
scope. Leave PDF processing, BookKeeper, Aurora, migrations, reconciliation,
categorization and Bank of Baroda notification parsing outside this change.
Bank of Baroda statement PDFs continue through the existing PDF path.

Use synthetic inputs only. Never open private files or copy real messages,
identifiers, credentials or financial values into examples, tests or logs.
Keep the network block in [tests/conftest.py](../../tests/conftest.py). Live
Gmail or AWS access, deployment, workflow dispatch and backfills require
separate explicit approval.

## End-to-end flow

```mermaid
flowchart TD
    A[EMAIL_DISCOVERY] --> B[Select eligible EmailLabels]
    B --> C[Filter messages and resolve one label]
    C --> D[Conditional EmailTransactions insert]
    D --> E[DynamoDB Stream INSERT]
    E --> F[Same Lambda dispatches to SQS]
    F --> G[Same Lambda consumes EMAIL_EXTRACTION]
    G --> H[Load registration, message and route]
    H --> I{Registered processing type}
    I -->|PDF| J[Existing PDF processor]
    I -->|NOTIFICATION| K[Normalize HTML or plain text]
    K --> L[Extract and validate one transaction]
    L --> M[Reserve JSON destination and processing time]
    M --> N[Upload version 3 JSON]
    J --> O[Upload unlocked PDF]
    N --> P[Persist successful outcome]
    O --> P
```

The diagram shows successful deliveries. See [failure handling](#failure-handling)
for exclusions, retries and review cases.

## Implementation order

### 1. Build the notification processor

Create `personal_finance/email_reader/file_processor/notification_processor.py`
and `tests/email_reader/test_notification_processor.py`. Export one public
function through [file_processor/__init__.py](../../personal_finance/email_reader/file_processor/__init__.py).

```python
def extract_notification(label: str, body: str) -> dict:
    """Return the validated transaction fields for one normalized alert."""
```

Keep the parent class, eight label-specific classes and a label-to-class
dictionary in this module. No external I/O, separate registry package or
BookKeeper dependency is needed.

- `NotificationProcessor` initializes all 16 fields to `None`, applies named
  regex groups, normalizes values, validates and returns the dictionary.
- Subclasses declare their templates, date and time formats, institution
  code, instrument type and any constants warranted by the matched template.
  `HdfcUpdate` can inherit the pattern from `HdfcCCExpense`.
- Use the exact `selected_label` to choose a class. The caller checks issuer
  and subject against the supported template before passing in the body. A label or a
  folder alone cannot establish the transaction type.
- Match a complete financial event. Require exactly one unambiguous result
  before export. Do not select the first number, date or successful regex
  match when competing candidates exist.

#### Initial template coverage

The eight labels use the following templates. Check new wording with
synthetic examples in [the variant tests](../../tests/email_reader/test_alert_variants.py).
The issuer, subject and body must agree before export.

| Exact label | Class | `institution_code` | Evidence to capture |
|---|---|---|---|
| `Bank/HDFC/CCExpense` | `HdfcCCExpense` | `hdfc_credit_card` | Card debits, older card usage confirmations and paid mandates. Exclude upcoming mandates. |
| `Bank/HDFC/Update` | `HdfcUpdate` | `hdfc_credit_card` or `hdfc_bank_account` | HDFC card layouts, UPI debits and credits, IMPS debits and NEFT or RTGS deposits. Use the source account for an outgoing IMPS transfer. |
| `Bank/SBI/Transactions` | `SbiTransactions` | `sbi_bank_account` | Transfer tables and compact credits, NACH debits, cheque payments, debit card purchases and completed fund transfers. |
| `Bank/SBI/SBICC/Expenses` | `SbiCCExpenses` | `sbi_credit_card` | Card spending, processed automatic bill payments and recurring mandate debits. A bill or mandate ID is not a transaction reference. |
| `Bank/SBI` | `SbiNotification` | `sbi_bank_account` | Same SBI account formats, including executed standing instructions and scheduled transfers. Exclude due notices. |
| `Bank/ICICI` | `IciciNotification` | `icici_bank_account` | Interest credits, online IMPS, RTGS, NEFT and UPI payments, and mobile payments with a transaction ID. Separate the interest period. |
| `Bank/ICICI/ICICI-CC` | `IciciCCNotification` | `icici_credit_card` or `icici_bank_account` | Purchases, confirmed card payments and completed reversals. Only an explicit online account payment can select the bank template. Competing card cues fail closed. |
| `Bank/Scapia` | `ScapiaNotification` | `federal_credit_card` | Successful purchases with a merchant and date, and dated UPI bill receipts. Use payment time, not processing time. |

Reuse the institution identifiers from the existing
[statement readers](../../personal_finance/book_keeper/statement_readers/readers/).
Do not rename existing reader keys. The observed templates do not establish
support for every debit, refund, reversal or payment channel.

#### SBI notification rules

- Prefer structured HTML when Gmail offers multiple alternatives. Use plain
  text when HTML is missing, empty or undecodable. A flattened NEFT credit
  needs the complete ordered fields, including the sender bank boundary.
- Accept structured NEFT, RTGS, IMPS and UPI alerts and complete flattened
  transfers. For both SBI account labels and ICICI, named transfers must
  agree on direction and counterparty. An ATM withdrawal requires a debit.
- Accept `By`, `Sent by` or `Remitted by` as a remitter heading. Never
  substitute the sender bank for the remitter or the beneficiary account
  for the debited account.
- Recognize internet banking and YONO transfers, card purchases with a
  separate date and time row, cash deposits and narrated account debits.
  An automatic sweep **out** of savings into a fixed deposit is a debit
  on the savings account. A deposit opening alone gives no direction.
- Hold changes, feedback requests and cancelled or scheduled instructions
  are notices. A separate HDFC RTGS beneficiary confirmation also follows
  the exclusion rule below.
- Reuse the standing instruction reader on both SBI account labels. Preserve
  the original label for routing. Multiple competing movements fail closed.
- A TDR/STDR creation receipt or upcoming maturity notice alone does not
  establish a savings-account movement. Exclude those receipts, cheque-book
  issuance and email-address change confirmations. A separate auto-sweep
  debit remains eligible.
- SBI clearing credits that give only a cheque issue date and tax deductions
  without the transaction date fail with `missing_notification_date`.
  Retain them for review without reserving or uploading a JSON document.
  An unknown layout still fails with `unrecognized_notification_layout`.
- A separate delivery confirmation for the beneficiary ends as `EXCLUDED`
  with reason `beneficiary_credit_confirmation`. It creates no new JSON.
- After an approved deployment, retry failed extraction tasks through the
  existing queue. Rediscovery skips registered messages. Verify one upload
  per eligible message and no upload for exclusions before a wider replay.

### 2. Compose the version 3 document

Extend [MailTextProcessor](../../personal_finance/email_reader/file_processor/mail_text_processor.py)
to normalize decoded text or HTML for the selected reader. Handle plain text,
HTML fragments without a document wrapper, full HTML, entities, embedded logos
and tables. Remove styles, scripts and non-content markup. Preserve line,
row and cell boundaries where a field name and its value would otherwise merge.
Use the body parts available from the existing provider and test multipart
alternatives without double-counting the same event.

In [MailTextExporter](../../personal_finance/email_reader/email_extraction.py),
combine the registration metadata and the normalized message. The new path
replaces the temporary text body before storage.

```python
document["body"] = extract_notification(
    label=selected_label,
    body=document["body"],
)
```

Build the full [version 3 envelope](#version-3-json-contract) for new
notification registrations. Keep the existing PDF and legacy extraction
paths available. No raw text or HTML goes into the version 3 document.
Reprocessing an original message later requires an authorized Gmail read.

### 3. Select labels and discover messages

Update [lambda_handler.py](../../personal_finance/email_reader/lambda_handler.py)
and [email_discovery.py](../../personal_finance/email_reader/email_discovery.py).
Audit callers and tests that omit the switch before enforcing the new contract.
The three invocation examples below are alternatives.

**All eligible notification labels**

```json
{"event_type": "EMAIL_DISCOVERY", "has_attachment": false}
```

**One notification label**

```json
{"event_type": "EMAIL_DISCOVERY", "has_attachment": false, "label": "Bank/SBI/Transactions"}
```

**PDF discovery**

```json
{"event_type": "EMAIL_DISCOVERY", "has_attachment": true}
```

| Required Boolean | Eligible label | Message rule | Progress fields |
|---|---|---|---|
| `true` | `is_pdf = true` | Require a PDF. | `PdfProcessed`, `pdf_max_timestamp` |
| `false` | `is_email_notif = true` | Exclude any PDF, including messages with a useful body. | `Processed`, `max_timestamp` |

1. Restrict to the configured connection. Validate the Boolean switch and
   flag types. Reject an unknown, blank or ineligible explicit label.
   Both flags true permits two independent scans. Both false disables a label.
2. Apply the optional exact label filter to the scan. Retain the eligible
   label map for overlap checks, even in a single-label run. Exclude Bank of
   Baroda from notification processing.
3. Check for PDFs before registration. PDF discovery uses
   `get_pdf_message_metadata`. Notification discovery checks the identity
   and label from `get_message_metadata`, then calls the
   [Gmail reader](../../personal_finance/email_reader/gmail/gmail_reader.py)
   with `notification=True` to inspect attachments. Extraction uses the
   same mode. An `application/octet-stream` image needs an inline disposition,
   a PNG, JPEG or GIF filename and a content ID referenced by an HTML image.
   Genuine downloads still require review. Image bytes are never fetched
   to make this decision.
4. Prefer an eligible child over its parent when both label the same message.
   Compare whole path segments. If a single-label run selects a parent and
   the child wins, leave the message for the child's scan. For equivalent
   routes and templates, break ties by exact label name in ascending order.
   Fail on conflicting destinations or templates without a clear winner.
   Never use DynamoDB scan order to choose a folder.
5. Preserve pagination, boundary timestamp checks and conditional checkpoint
   updates. Advance only the selected checkpoint after the full label scan and
   successful registration. Count existing registrations toward progress.
   A failed label must not advance its checkpoint or block unrelated labels.

### 4. Register the intended output

Keep the conditional insert keyed by `(connection_id, message_id)` in
`EmailTransactions`. Add `processing_type` with values `PDF` or
`NOTIFICATION`. Retain the selected label and its ID, provider, message and
thread identity, receipt timestamps and existing metadata. Keep actual
attachment presence separate from processing intent. The current
`_message_record` sets `has_attachment` to a constant false. Replace that
placeholder with the observed value. Store no body in DynamoDB.

Extend [core/models.py](../../personal_finance/email_reader/core/models.py) and
[dynamodb/extraction_repository.py](../../personal_finance/email_reader/dynamodb/extraction_repository.py)
so extraction can load these fields and any prior export reservation.
Update [contracts](../../personal_finance/email_reader/core/contracts.py) and
[dependency wiring](../../personal_finance/email_reader/execution_context.py)
only where needed. Rediscovery of an existing key cannot trigger another insert.

### 5. Carry the extraction task through the existing queue

Keep [stream decoding](../../personal_finance/email_reader/dynamodb/stream.py)
and the existing Lambda event source checks. The raw DynamoDB event is an
AWS records batch. Add the marker to the **SQS message body** in
[extraction_queue.py](../../personal_finance/email_reader/extraction_queue.py).

```json
{
  "event_type": "EMAIL_EXTRACTION",
  "connection_id": "<connection-id>",
  "message_id": "<message-id>"
}
```

Accept existing identity-only queued tasks. Reject an unexpected explicit
marker. Load the authoritative registration before choosing a processor.
Rows without `processing_type` retain legacy behaviour. Reject unknown types
or a mismatch between the registered type and fetched message. Do not reroute
a notification to a PDF exporter or vice versa.

### 6. Resolve the prefix and persist exactly one object

Use the exact selected label in the SSM `statement-passwords` mapping.
The [settings loader](../../personal_finance/email_reader/core/secrets.py) and
[publishing script](../../.github/scripts/deploy-email-reader-secrets.sh)
already accept `[password, s3_prefix]`, `["", s3_prefix]` for passwordless
routes, and named settings containing only `s3_prefix`. Keep an existing
PDF password on a dual-purpose label. Never use it for JSON extraction.
Keep business-specific prefixes in SSM and supply the base folder only.

Update [core/routing.py](../../personal_finance/email_reader/core/routing.py)
and [email_extraction.py](../../personal_finance/email_reader/email_extraction.py)
to produce the following key for a new notification.

```text
<s3_prefix>/transactions/YYYY/MMM/<message-key>.json
```

- Use the calendar year and English month abbreviation from the offset-aware
  `received_at_local`. Verify the runtime uses the intended local timezone.
  An alert received in January for a December transaction belongs in
  `transactions/2027/Jan/` for a January 2027 receipt, even if processed later.
  Keep the December transaction date in the body.
- Preserve the SHA-256 message key in `email_json_destination` derived
  from the connection and message identity. Append the transactions directory
  once. Fail on a missing or invalid prefix.
- Reserve the destination and first processing timestamp in `mail_export`
  before uploading. If already reserved, reuse both even after a month or
  configuration change. A worker losing a reservation race must use the
  winning reservation on retry.
- Use [S3Api](../../personal_finance/email_reader/s3/s3_api.py) for UTF-8 JSON.
  Preserve conditional writes and verification of existing content. Never
  overwrite a conflicting object. Record `extraction_objects` and mark
  `COMPLETED` only once storage is confirmed.

## Version 3 JSON contract

Keep the version 2 reference metadata names. Change `schema_version` to `3` and replace
the raw `body` string with a single object. This synthetic example uses
placeholders for identifying values. Its destination is
`<s3_prefix>/transactions/2027/Jan/<message-key>.json`.

```json
{
  "schema_version": 3,
  "provider": "gmail",
  "processing_type": "NOTIFICATION",
  "message_id": "<message-id>",
  "thread_id": "<thread-id>",
  "selected_label": "Bank/ICICI/ICICI-CC",
  "from": "<sender>",
  "to": ["<recipient>"],
  "subject": "<subject>",
  "received_at_utc": "2026-12-31T19:00:00.000+00:00",
  "received_at_local": "2027-01-01T00:30:00.000+05:30",
  "processed_at": "2027-02-01T07:00:00.000+00:00",
  "body": {
    "transaction_date": "2026-12-31",
    "posted_date": null,
    "description": "<merchant descriptor>",
    "direction": "debit",
    "amount": "1250.00",
    "currency": "INR",
    "reward_points": null,
    "source_comments": "UPI",
    "institution_code": "icici_credit_card",
    "statement_type": "credit_card",
    "account_reference": null,
    "reference_number": "<reference>",
    "running_balance": null,
    "value_date": null,
    "transaction_time": null,
    "source_page_number": null
  }
}
```

The receipt timestamps describe the same instant with explicit offsets.
`processed_at` is the reserved UTC timestamp. Keep all 16 body keys, including
JSON `null` for missing optional values. Never use empty strings, invented
zeroes or the string `"null"` to fill gaps.

| Body field | Required value | Extraction rule |
|---|---|---|
| `transaction_date` | Yes | ISO date of the event, using the matched template's date format. |
| `posted_date` | No | ISO posting date only when stated separately. |
| `description` | Yes | Merchant, counterparty or transaction narration without surrounding boilerplate. |
| `direction` | Yes | `debit` or `credit` from the recognized event. |
| `amount` | Yes | Finite nonnegative decimal string. Keep the direction separate. |
| `currency` | Yes | Three uppercase letters from an explicit currency or unambiguous template indicator. |
| `reward_points` | No | Integer points explicitly associated with this event. |
| `source_comments` | No | Short explicit context such as payment mode or interest period. |
| `institution_code` | Yes | Code from the [matched reader](#initial-template-coverage). |
| `statement_type` | Yes | `bank_account` or `credit_card` from the matched instrument. |
| `account_reference` | No | Masked source account or card suffix when available. |
| `reference_number` | No | Transaction reference, UTR or RRN as text. Preserve leading zeroes. |
| `running_balance` | No | Finite decimal string for the explicit post-event balance. Ignore card limits. |
| `value_date` | No | ISO effective date only when specified. |
| `transaction_time` | No | Local time in 24-hour format when unambiguous. Leave ambiguous 12-hour values null. |
| `source_page_number` | Always null | Email has no PDF page. |

Parse monetary values with `Decimal`, validating grouping before removing
separators. Serialize as plain decimal strings without a float conversion.
Use `YYYY-MM-DD` for dates. Never substitute a receipt date or time for a
missing transaction value. Never infer AM or PM from delivery time.

### Relationship to source_tracker

The body mirrors the transaction columns in
[migration 0003](../../personal_finance/data-auto-deploy/sql/source/0003_create_source_tracker.sql)
and [migration 0006](../../personal_finance/data-auto-deploy/sql/source/0006_extend_statement_and_transaction_fields.sql).
Keep `source_record_id`, `statement_uuid`, `source_row_locator`,
`transaction_hash`, `raw_fields` and `ingested_at` out of the body. Those
fields concern persistence and statement identity. The current table
requires a statement and row locator, so this JSON cannot be inserted
directly as a confirmed statement row.

Keep `source_comments` because the SQL column exists. The current
[BookKeeper serializer](../../personal_finance/book_keeper/database_writer/serialization.py)
omits it. The [notification writer](notification-ingestion.md#2d4-write-one-notification-atomically)
must map it explicitly.
Do not change statement hashes, reader identities or SQL in Phase 2C.
See [the storage decision](notification-ingestion.md#storage-decision).

## Failure handling

| Situation | Expected result |
|---|---|
| Recognized OTP, marketing, KYC, reminder or unsuccessful attempt | Exclude from spending. Write no JSON. Record a fixed exclusion reason. |
| Unrecognized layout, missing required field, invalid amount or date, or multiple possible events | Fail closed. Write no JSON and retain a fixed reason for review. |
| Recognized event missing an optional field | Export once with that key set to `null`. |
| Missing route, conflicting labels or unavailable body | Do not guess a destination or produce a partial document. Report the failure at the affected stage. |
| Queue redelivery, concurrent workers or lost acknowledgement | Reuse the registration and reservation. Verify existing content before accepting success. |
| Transient provider, DynamoDB or S3 failure | Preserve retry state and report affected records through the existing batch failure handling. |
| Existing S3 key with different content | Leave the object untouched. Report a conflict for review. |

The current extraction outcomes are `COMPLETED`, `NO_PDF` and `FAILED`.
**Proposed implementation detail for review** — add a terminal `EXCLUDED`
outcome for positively identified non-transaction messages. Define it in
the model, repository and extraction handler together. Acknowledge a known
exclusion on replay without another upload or retry. Reserve `NO_PDF` for
its existing use. Unknown layouts must remain visible failures.

Gmail 403 responses with recognized SDK details use `gmail_rate_limited`
or `gmail_access_denied`. Discovery waits for quota failures. An unspecified
403 retains `gmail_access_denied_or_rate_limited`. Extraction leaves provider
failures retryable through SQS.

Keep the existing Stream and SQS partial batch response conventions. Test
that persisting `FAILED` still reports the failed item for retry and eventual
dead-letter handling. Log fixed reason codes and counts only. Never log the
body, extracted values, headers, identifiers, label names, paths or secrets.

## Acceptance checks

Use synthetic fixtures and mocked services. Each row below is an offline
check for the implementing agent. The first test file is new. The others
are in [tests/email_reader](../../tests/email_reader/).

| Tests | Evidence required |
|---|---|
| `test_notification_processor.py` | Cover the original layouts and use `test_alert_variants.py` for additional variants across all eight labels. Assert all 16 keys, exact decimals, date formats, time ambiguity, nulls, merchant boundaries and rejection of invalid or competing events. Include promotions, credit limits, KYC, OTP and failed attempts. |
| `test_mail_text_processor.py` | Exercise plain text, HTML, table fragments, entities, inline images and multipart duplicates. Verify the selected text preserves field boundaries. |
| `test_lambda_handler.py`, `test_discovery.py` | Exercise all three discovery examples, omitted and malformed flags, wrong connection, invalid labels, both flags true or false, PDF exclusion, unsupported attachments, overlap, pagination and independent checkpoints. |
| `test_dynamodb_email_records.py`, `test_stream.py`, `test_execution_context.py` | Verify conditional insert, registration round trip, INSERT-only dispatch, new and legacy queue bodies, invalid markers and partial batch failures. |
| `test_secrets.py`, `test_routing.py`, `test_s3.py` | Verify passwordless and dual-purpose routes, missing routes, shared prefixes, receipt timezone and year boundaries, stable keys and conditional writes. |
| `test_extraction.py`, `test_pipeline_integration.py` | For every supported label, drive discovery through registration, Stream and SQS to the exact S3 key and complete JSON. Assert no raw body, no duplicate after retry, stable reservations after route changes, correct failure states, legacy handling and unchanged PDF output. |

Run from the repository root after adding the processor and again after
integration. Record results, skipped tests and anything unverified.

```shell
python -m pytest tests/email_reader/test_notification_processor.py
python -m pytest tests/email_reader
```

Update the documentation and [changelog](../../CHANGELOG.md) with the actual
behaviour, including the final exclusion decision. Local completion requires
the offline checks above. Live verification is a separate step.

## Before an approved pilot

- Verify all eight exact label flags, SSM base prefixes and permitted S3
  write locations. Confirm the intended local timezone in the Lambda.
- Resolve the `Bank/SBI` destination explicitly. The previously proposed
  card folder conflicts with the bank transfer template. Check the shared
  HDFC card routes too. Never infer the S3 path from the institution code.
- Keep `Bank/Scapia` notification-only with `is_pdf = false` until its PDF
  password and processing are ready. Keep both ICICI routes usable for the
  applicable modes. Leave Bank of Baroda on the PDF path.
- Verify existing callers supply the new Boolean and that queued legacy
  tasks still work. Confirm a bounded history strategy before invoking
  discovery. **A single label does not bound history.** With
  `Processed = false`, discovery can scan the full history even with a
  populated `max_timestamp`. Do not reset checkpoints or delete registrations
  to force replay.
- After explicit approval, pilot one label over the agreed range. Verify
  the selected route, registration, S3 month, JSON shape and replay result
  before expanding. Obtain separate approval for deployment and backfills.
