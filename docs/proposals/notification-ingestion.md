# Notification ingestion

**Phase 2D. Status: live on dev.** See [all proposals](README.md).

## Storage decision

**Decision recorded 27 December 2026.** Use a separate Aurora table named
`source.transaction_notifications` for email alerts. Keep
`source.source_tracker` for confirmed statement postings. A successful
notification import means BookKeeper saved the alert. Only a later match to a
posting can confirm it.

**Alternative not chosen:** extend `bookkeeper_tracker` with document type
and `source_tracker` with source kind, verification status and a self-reference
to the confirmed posting. Existing statement rows remain confirmed. Every
consumer must then filter provisional and matched rows correctly.

**Implementation status.** Phase 2D is implemented and deployed to dev. The
migration is split into `0009` to `0012`, and `0013` keeps alerts out of
`v_statement_summary`. On 28 December 2026 the maintainer replayed the
existing files and confirmed no failed revisions. Delivery of a new alert
through the S3 rule has not been confirmed separately. Since then, new alerts
have been saved, and the [ledger](ledger.md#alerts-and-statements) joins them to their statements.

**Status and scope.** The following sections are an implementation handoff.
The table choice is agreed. The column definitions, interfaces, reason codes
and rollout sequence below are proposed implementation details. No migration,
consumer, trigger change, replay or matching job is delivered by this note.
The Phase 2C scope and implementation status above apply to Email Reader only.

| Milestone | Deliverable | Completion boundary |
|---|---|---|
| [Phase 2C · Email Reader](email-notifications.md) | One structured version 3 JSON object per eligible message | Verified S3 write and extraction outcome in DynamoDB |
| Phase 2D · BookKeeper ingestion | One durable provisional record per distinct notification, traceable to its S3 version and deliveries | Replay is safe, failures are visible and confirmed postings and totals are unchanged |
| [Phase 2E · Reconciliation](notification-matching.md) | Link an alert to a confirmed posting in either arrival order | Preserve both records and count the financial movement once |

## Flow

Use the existing BookKeeper Lambda, SNS topic, SQS queue and DLQ. Keep
Email Reader discovery, Gmail access, SSM routes, extraction queue and
regex processing unchanged. Bank of Baroda remains PDF-only. An excluded
or failed email without an S3 object never reaches BookKeeper.

```text
Email Reader → versioned S3 object → ObjectCreated → SNS → SQS
  → BookKeeper Lambda → record receipt → decode each S3 revision
      ├─ statement PDF → existing statement reader → source.source_tracker
      └─ transaction JSON → version 3 reader → source.transaction_notifications
  → record the outcome of each revision, then the SQS receipt outcome
```

Implement in sections 2D.1 through 2D.6 below. **Deploy the schema and
consumer before enabling JSON delivery.** Existing objects need an explicitly
approved replay after the consumer is ready.

## 2D.1 Define storage and identity

Start with [the migration guide](../../CONTRIBUTING.md#change-the-database-schema)
and [the existing source migrations](../../personal_finance/data-auto-deploy/sql/source/).
The next available filename at this handoff is
`0009_create_transaction_notifications.sql`. Recheck the number before
creating it. Add one forward migration in that directory. Leave applied
files intact and let the runner own the transaction. Include constraints,
indexes and grants in the migration. A push changing migration SQL on
`dev`, `qa` or `main` triggers live schema deployment.

Keep these three identities separate throughout the writer and tests.

| Identity | Key and owner | Behaviour |
|---|---|---|
| SQS delivery | `source.bookkeeper_messages.sqs_message_id` | Preserve receipt counts, processing token, raw S3 event and ordered `statement_revisions` from migration 0008. One receipt can describe several objects. |
| S3 revision | `source.bookkeeper_tracker` unique on `(s3_bucket, s3_key, s3_version_id)` | Claim each version independently. Its existing UUID primary key is named `statement_uuid`. Keep that name for compatibility. |
| Notification | `source.transaction_notifications.message_key` | One logical alert across deliveries, retries and copies. Different messages with otherwise identical financial fields remain distinct. |

Use the filename stem produced by
[`email_json_destination`](../../personal_finance/email_reader/core/routing.py).
It is the lowercase SHA-256 digest of the producer's serialized connection
and message identifiers. Version 3 contains one event and omits the
connection ID. Validate the stem's format and trust only the configured
producer locations. BookKeeper cannot recompute the digest from the Gmail
message ID alone. A future multi-event contract needs a versioned identity
including event position before it can be accepted.

**Tracker changes.** Add `document_type text NOT NULL DEFAULT 'STATEMENT'`
with allowed values `STATEMENT` and `NOTIFICATION`. This preserves existing
rows and PDF inserts. Set the type explicitly on new claims and require it
to agree on subsequent claims. Keep the revision uniqueness constraint,
lease, status rules and `duplicate_of` relationship. Leave PDF checksum,
statement fingerprint, period and summary fields empty for notifications.
Review PDF-only queries in [recover.py](../../personal_finance/book_keeper/recover.py)
and [reconcile.py](../../personal_finance/book_keeper/reconcile.py) and scope
them to statements before enabling JSON delivery.

**New table.** Use the following metadata columns in addition to all 16
body columns. Store the original version reference once through the tracker.
Do not copy the email body, sender, recipients or subject into the new table.

| Column | PostgreSQL type and constraints | Value |
|---|---|---|
| `notification_id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | Internal identity |
| `document_id` | `uuid NOT NULL UNIQUE REFERENCES source.bookkeeper_tracker(statement_uuid)` | Canonical notification revision, never a fabricated PDF |
| `message_key` | `text NOT NULL UNIQUE`, check `^[0-9a-f]{64}$` | Validated filename stem |
| `schema_version` | `integer NOT NULL`, check equals 3 | Input contract version |
| `provider`, `message_id`, `thread_id`, `selected_label` | Each `text NOT NULL`, nonblank | Corresponding envelope values. Gmail IDs are text. |
| `received_at` | `timestamptz NOT NULL` | Instant from `received_at_utc` after validating the local representation |
| `processed_at` | `timestamptz NOT NULL` | Email Reader's reserved processing timestamp |
| `ingested_at` | `timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | First successful BookKeeper insert |
| `verification_status` | `text NOT NULL DEFAULT 'PROVISIONAL'` | Allow `PROVISIONAL`, `MATCHED`, `REVIEW` |
| `matched_source_record_id` | Nullable `bigint REFERENCES source.source_tracker(source_record_id)` | Confirmed posting selected in Phase 2E |
| `match_method`, `verified_at` | Nullable `text` and `timestamptz` | Evidence rule and confirmation instant |

Require all three match fields together for `MATCHED` and all three null
otherwise. Phase 2D inserts only `PROVISIONAL`. Keep the original local
receipt offset available through the versioned JSON. A PostgreSQL
`timestamptz` represents an instant and does not retain the original offset.

**Body mapping.** Use the exact JSON names as SQL column names. The
[producer field definitions](email-notifications.md#version-3-json-contract) govern semantics.
All keys must be present even when their values are null.

| Body keys | PostgreSQL type | Validation and nullability |
|---|---|---|
| `transaction_date` | `date NOT NULL` | Actual transaction date |
| `posted_date`, `value_date` | `date` | Nullable, independent of receipt date |
| `description`, `institution_code` | `text NOT NULL` | Nonblank |
| `direction` | `text NOT NULL` | Check `credit` or `debit` |
| `amount` | `numeric NOT NULL` | Finite and nonnegative, direction supplied separately |
| `currency` | `text NOT NULL` | Check `^[A-Z]{3}$` |
| `reward_points` | `bigint` | Nullable integer |
| `source_comments`, `account_reference`, `reference_number` | `text` | Nullable, preserve masking and leading zeroes |
| `statement_type` | `text NOT NULL` | Check `bank_account` or `credit_card` |
| `running_balance` | `numeric` | Nullable, finite, may be negative |
| `transaction_time` | `time without time zone` | Nullable local event time |
| `source_page_number` | `integer` | Check `IS NULL` for version 3 |

Add a lookup index on `(institution_code, statement_type, transaction_date)`
and a partial index on non-null `matched_source_record_id`. Keep external
references and transaction hashes non-unique. Grant the existing
`bookkeeper_writer` role only the new table access required for insertion
and duplicate comparison (`INSERT`, `SELECT`). No notification updates or
changes to confirmed postings are needed for Phase 2D.

## 2D.2 Route each S3 revision

1. Keep [notifications.py](../../personal_finance/book_keeper/notifications.py)
   responsible for SQS and raw S3 event decoding. Retain URL decoding,
   `ObjectCreated:*`, bucket, key and version checks, S3 test events and
   independent validation of siblings. Reject absent, blank or unversioned
   JSON identities. Never fall back to the latest version.
2. In [book_keeper.py](../../personal_finance/book_keeper/book_keeper.py),
   dispatch inside `_process_documents()` before `process_statement()`
   claims a revision. Reuse `StatementRevision` and `StatementClaim` from
   [ingestion_models.py](../../personal_finance/book_keeper/ingestion_models.py).
   The existing receipt and revision serialization must remain readable.
3. Route existing PDFs through the current statement flow unchanged. For
   JSON, require the approved bucket and input prefix plus the exact suffix
   `/transactions/YYYY/MMM/<message-key>.json`. Require four year digits,
   an English month abbreviation `Jan` through `Dec` and the 64-character
   lowercase hexadecimal stem. Reject unrelated JSON, empty path segments,
   traversal segments and unsupported formats with a fixed reason. Never
   attempt PDF parsing as a fallback.
4. Call `process_notification(revision)` for matching paths. Inject the
   reader and writer in [lambda_handler.py](../../personal_finance/book_keeper/lambda_handler.py)
   using the existing Aurora client. Preserve the flattened ZIP import
   bootstrap and readiness checks. Use `book_keeper.*` imports. Expose the
   approved bucket and input prefix to the runtime from stack configuration
   if needed. IAM scope alone does not supply Python configuration.

Keep the existing independent commits and aggregate failures. A bad JSON
record must not prevent a valid sibling PDF from being processed. Preserve
the existing PDF count contract. Report newly inserted notifications
separately from `processed_statements`, duplicates and failures.

## 2D.3 Read and validate version 3

Add `personal_finance/book_keeper/notification_readers/` with `__init__.py`,
`models.py` and `notification_reader.py`. Provide a single
`NotificationReader.read(revision) -> TransactionNotification` returning a
typed immutable object. Use one reader for all [eight labels](email-notifications.md#initial-template-coverage).
Email Reader already resolved the sender, template, direction and merchant.
BookKeeper needs no email regex, PDF reader, password or Gmail dependency.

1. Read the exact bytes with `VersionId=revision.version_id`. The existing
   [S3 document store](../../personal_finance/book_keeper/statement_readers/storage/s3_document_store.py)
   supports versioned reads via `read(revision.location, version_id=...)`.
   Use its content bytes without invoking PDF extraction.
2. Decode strict UTF-8 and require a JSON object with unambiguous keys.
   Require integer version 3, provider `gmail`, type `NOTIFICATION`, nonblank
   message, thread and label values, and one object-valued `body`. Reject
   legacy text exports, raw HTML, arrays, duplicate keys and unknown versions.
3. Require offset-aware receipt and processing timestamps. Both receipt
   representations must describe the same instant. Check the folder against
   `received_at_local`, including year rollover. The [example above](email-notifications.md#version-3-json-contract)
   belongs in January while its transaction remains in December.
4. Validate the exact body key set and allowed instrument combinations.
   Use the body for the instrument. HDFC Update and the ICICI card child
   label can carry account activity. A folder or label alone is insufficient.
5. Parse ISO calendar dates and local `HH:MM` or `HH:MM:SS` strictly.
   Require plain decimal strings for money and convert directly to
   `Decimal`. Reject floats, non-finite values, invalid signs, booleans
   masquerading as integers, blank required text and malformed references.
   Preserve JSON nulls as Python `None` and SQL `NULL`. Never fill missing
   fields from the receipt time, file path or account balance.

## 2D.4 Write one notification atomically

Add `personal_finance/book_keeper/database_writer/notification_writer.py`.
Share the existing [Aurora writer](../../personal_finance/book_keeper/database_writer/aurora_writer.py)
receipt, claim and failure logic where possible. Extend the claim operation
with a document type that defaults to `STATEMENT` for existing callers.
Use a dedicated `save_notification(claim, notification)` operation. Never
call `source.prepare_statement`, compute a PDF fingerprint or create
`source_tracker` rows for an alert.

1. Claim the revision atomically using its bucket, decoded key and version.
   Return a no-op for `COMPLETED` or `DUPLICATE`. A live competing lease
   is retryable. Keep the current three-minute lease and token fencing.
2. Read and validate the object outside the write transaction. On failure,
   use the owned claim to record the fixed reason and failure status.
3. Open one Aurora transaction. Lock the tracker row and verify type,
   `IN_PROGRESS`, matching token and unexpired lease. Insert the mapped
   fields with bound parameters, including `source_comments`. Pass exact
   decimal strings cast to SQL numeric. Do not use the float conversion in
   `FinancialTransaction.to_dict()`.
4. Resolve races with the unique `message_key` constraint. Use
   `ON CONFLICT (message_key) DO NOTHING RETURNING notification_id`.
   If no row was inserted, read the canonical row in the transaction and
   compare provider, message and thread IDs, selected label, receipt instant,
   schema version and all 16 normalized body values with null-safe equality.
   Exclude processing timestamps, storage identity and later verification
   fields. Never overwrite the original alert.
5. Apply the outcome below and check the owned tracker update affected
   exactly one row. Recheck claim ownership and lease before finalization.
   Clear the lease and token. Commit the insert and tracker outcome together.
   If ownership is lost, roll back. Update the SQS receipt separately only
   after all revisions have been attempted.

| Result | Revision outcome | Effect on financial data |
|---|---|---|
| New key | `COMPLETED`, set completion time | One `PROVISIONAL` row |
| Same revision already complete | Acknowledge existing outcome | No write to the notification table |
| New revision, same key and same normalized data | `DUPLICATE`, set `duplicate_of` to canonical `document_id` | No additional row, preserve any match |
| Same key, conflicting data | Roll back and record `FAILED` with `notification_conflict` under the owned claim | Preserve original, require human review |
| Different keys, identical transaction details | Complete each independently | Keep both alerts for subsequent matching |

**Migration 0008 constraint.** The unique `bookkeeper_active_filename`
index covers completed rows by bucket and normalized filename. Resolve
duplicate or conflicting content **before** marking the new version complete.
The canonical version stays `COMPLETED`. A duplicate points directly to
it. Keep the existing filename, fingerprint and PDF protections intact.
Trace any delivery via `statement_revisions` → tracker revision →
`COALESCE(duplicate_of, statement_uuid)` → notification `document_id`.

**Failure and retry policy.** Extend `failure_code()` and explicitly classify
each new exception in `PERMANENT_FAILURES` or the retryable path. Suggested
permanent codes are `unsupported_notification_path`,
`unsupported_notification_schema`, `invalid_notification_payload` and
`notification_conflict`. Use existing transient read and claim handling.
If a database write or commit times out, its result is uncertain. Do not
repeat the write or blindly mark the claim failed. Surface the uncertainty,
then use persisted state and the lease on redelivery to determine the result.

BookKeeper currently uses batch size one and raises on a failed delivery.
Keep that acknowledgement policy, including DLQ handling. A stored
`FAILED` status alone does not acknowledge an SQS message. When failures
are mixed, preserve the retryable cause. Log fixed reason codes and counts
only. Keep raw S3 receipt auditing separate from application logs.

## 2D.5 Verify offline before deployment

Use synthetic version 3 documents and mocked services. Extend
[the BookKeeper tests](../../tests/book_keeper/) and
[fake_database.py](../../tests/book_keeper/fake_database.py) to model the new
claim type, constraints, atomic writes and duplicate outcomes. Keep the
existing PDF duplicate rules. Add migration checks under
[tests/data_auto_deploy](../../tests/data_auto_deploy/).

| Test area | Required evidence |
|---|---|
| Contract | All eight labels, both mixed-instrument cases, all 16 fields, leading zeroes, nulls, exact money, negative balance, valid zero amount and year rollover. Compare synthetic Email Reader output with the consumer in tests only. |
| Reject invalid input | Missing or extra body keys, v1/v2, wrong type, multiple events, duplicate JSON keys, invalid dates, inconsistent receipt timestamps, malformed currency, numeric floats, unsupported path and missing version. No financial insert. |
| Transport and routing | Raw S3 via SQS, encoded key, test event, exact version read, mixed PDF/JSON siblings, invalid sibling, no PDF calls for JSON and no notification calls for PDF. |
| Database | Migration preserves old rows and grants. Verify FK, unique key, null and match checks, claim token loss, expired lease, concurrent inserts, rollback and uncertain commit. Test duplicate versions against the completed-filename index. |
| Replay | Same receipt, different receipt for same version, identical new version, conflicting version, two real same-value events and replay after matching. Verify canonical links and stable counts. |
| Regression | PDF processing, fingerprints, recovery, statement reconciliation and package imports remain intact. Verify sanitized errors, receipt outcomes and unchanged confirmed totals. |

Run from the repository root with Python 3.14.

```shell
python -m pytest tests/book_keeper
python -m pytest tests/data_auto_deploy
python -m pytest tests/email_reader
```

Report pass, fail and skip counts. A skipped `test_migration_safety.py`
means the SQL safety checks did not run. Leave private tests disabled.
Check the packaged Lambda imports and validate changed templates offline.
Use a disposable local PostgreSQL database where available to verify real
constraint and concurrency behaviour. Document anything verified only with
fakes. Update architecture documentation and the changelog when implementing.

## 2D.6 Roll out and replay safely

These are future operations requiring explicit approval. The observations
below describe repository templates, not verified live infrastructure.

1. **Preflight.** Confirm the target environment, versioned bucket,
   permitted transaction prefixes, existing notification rules, queue,
   DLQ and installed migrations. Check
   [the Lambda template](../../infra/cfn/book-keeper-lambda.yml) for
   `s3:GetObjectVersion` under `InputObjectPrefix`. Keep the Lambda timeout
   below the lease and queue visibility at least six times the timeout.
2. **Schema first.** Apply the new migration through the approved schema
   workflow. Verify types, grants, indexes, existing tracker defaults and
   unchanged confirmed row counts. Then deploy the compatible BookKeeper
   package and runtime configuration. Verify PDF processing before enabling
   the new producer events.
3. **Pilot before broad activation.** Start with `Bank/SBI/Transactions`
   and one agreed receipt month. Use a controlled new object in an isolated
   environment or a separately approved single-version replay through the
   queue as described in step 5. Shared folders require checking
   `selected_label`. Verify one eligible alert reaches a completed tracker
   revision and a provisional row. Repeat the delivery and verify no extra
   row. Confirm a PDF still follows its original path.
4. **Enable future delivery.** In [s3.yml](../../infra/cfn/s3.yml), preserve
   the existing PDF rule and add a separate `s3:ObjectCreated:*` rule for
   the approved statements prefix and `.json` suffix to the same SNS topic.
   Review any unrelated JSON under that prefix before activation. Narrow
   the prefixes if needed. The raw delivery subscription in
   [sqs.yml](../../infra/cfn/sqs.yml) already matches `*/statements/*`.
   Verify the deployed filter accepts the nested transaction keys. Keep
   the existing queue and event source mapping if that check passes.
   A broad prefix can activate all labels immediately. Verify an actual
   new object reaches BookKeeper through S3 and SNS before backfilling.
   Stop on unexpected conflicts or DLQ growth.
5. **Replay existing files separately.** A new rule does not emit creation
   events for old objects. With separate backfill approval, enumerate the
   bounded, eligible version 3 object versions and submit their original
   bucket, URL-encoded key and version in the same raw S3 event shape
   through the approved BookKeeper queue path. Do not rewrite objects,
   reset discovery, rerun Gmail extraction or invoke PDF recovery tools.
   Track success, duplicates, conflicts and failures by distinct revision.
6. **Verify and expand.** Replaying the same set must add zero notification
   rows. Compare distinct eligible message keys with canonical rows, account
   for every failed revision, verify the receipt trace and confirm statement
   counts and totals did not change because of alerts. Expand by label and
   month only after sign-off. On failure, disable only the new JSON rule,
   preserve queued work and database history, and keep a JSON-capable
   consumer until outstanding deliveries are accounted for.
