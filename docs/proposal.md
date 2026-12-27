# Investment statements and transaction notifications

**Planned for 26 December 2026** — Work on Phase 2B and
[Phase 2C](#phase-2c--email-reader-implementation) together. Phase 2C ends
when Email Reader saves notification JSON in S3. Transaction parsing,
database changes and reconciliation remain deferred. Live access, deployment
and backfills require separate approval.

## Where to resume

Start Phase 2B with **2B.1 — Inventory the available evidence** before
choosing tables or building readers. The Phase 2C implementation can proceed
in parallel using synthetic messages and mocked services.

1. Refresh the Gmail inventory for Zerodha, Paytm Money, Angel One, Vested,
   CDSL, CAMS, KFintech and other investment providers. Group by provider,
   document type, format, date range and whether a password is needed.
   Separate contract notes, cash ledgers, holdings, trade confirmations
   and link-only messages.
2. Sample bank and card alerts across issuers and months with known statement
   coverage. Include messages with multiple labels, attachments, inline logos,
   failed payments, reversals and refunds. Identify which fields can actually
   link each alert to a statement row.
3. Compare those samples with confirmed Aurora postings in read-only mode.
   Count exact, uniquely inferred, ambiguous and unmatched cases per issuer.
   Manually review a sample of proposed matches and record false positives.
4. Produce a provider and format matrix, anonymized parser fixtures, a field
   mapping and a reconciliation accuracy report. Pick one investment provider
   and one bank or card issuer for a pilot. Review the open decisions below
   before changing the database.

Count the confirmed source rows and the investment or pension email candidates
before measuring coverage. Earlier candidates were identified from email
metadata and could include notices or repeated deliveries.

Keep raw email bodies, statements, account identifiers and credentials out of
Git, logs and shared reports. Use the existing Email Reader password mechanism
when inspecting encrypted PDFs.

## What each source establishes

| Evidence | What it establishes | How to use it |
|---|---|---|
| Bank statement | Posted cash movements, transfers and payments | Confirm the cash entry and use the narration to help categorize it. |
| Credit card statement | Posted purchases, fees and refunds | Use the merchant and transaction details for spend categorization. Link a card repayment to its bank debit so spending is counted once. |
| Broker contract note or transaction statement | Executed trades, units, prices and charges | Confirm investment activity using provider and trade identifiers. |
| Broker cash ledger | Funding, withdrawals and settlement movements | Reconcile with bank transfers and trades. |
| CDSL or other depository statement | Security movements and holdings | Check positions and delivery. A holdings snapshot must never create a new purchase for every holding. |
| Bank, card or investment alert | Early evidence of activity | Show eligible activity provisionally until confirmed, reversed or reviewed. |

For example, a ₹10,000 bank transfer to a broker, a ₹10,000 ledger credit,
a ₹9,980 purchase, ₹20 in charges and a depository credit can describe one
funding and trading sequence. Preserve the observations. Phase 3 Ledger should
link the transfer, trade and fees without counting each as separate spending.

## Current ingestion path and gaps

1. [Email discovery](../personal_finance/email_reader/email_discovery.py) reads the watched
   DynamoDB `EmailLabels` for the connection, optionally scoped to one label.
   `has_attachment: true` filters for PDFs. **False or omitted includes all
   eligible emails**, including those with attachments. The PDF and general
   scans have separate timestamp checkpoints.
2. `EmailTransactions` registers each `(connection_id, message_id)` once.
   DynamoDB Streams sends inserts to the Email Reader dispatcher, which
   enqueues extraction in SQS. The same Lambda consumes that queue.
   Registering a second label or rediscovering an existing email does not
   create another insert.
3. [Email extraction](../personal_finance/email_reader/email_extraction.py) exports attachment-free
   email bodies and metadata to
   `<s3_prefix>/transactions/YYYY/MMM/<message-key>.json`. For messages with
   attachments it processes eligible PDFs instead. A useful body can therefore
   be missed when the email also carries a document. The JSON path uses the
   export date. Use the event time from the message for matching.
4. [S3 notifications](../infra/cfn/s3.yml) currently select statement PDFs.
   SNS forwards matching events to the [BookKeeper SQS queue](../infra/cfn/sqs.yml).
   The [statement extraction service](../personal_finance/book_keeper/statement_readers/statement_extraction_service.py)
   accepts PDFs only. Enabling general discovery alone will not ingest JSON
   into Aurora.
5. BookKeeper records deliveries in `source.bookkeeper_messages`, document
   revisions in `source.bookkeeper_tracker` and confirmed postings in
   `source.source_tracker`. Preserve the duplicate protections in
   [migration 0008](../personal_finance/data-auto-deploy/sql/source/0008_statement_identity_and_message_trace.sql).
   Keep `(statement_uuid, source_row_locator)` unique. A transaction hash
   can legitimately repeat within a statement.

## Phase 2B — Investment ingestion and shared routing

### 2B.2 — Configure discovery

- Create or map Gmail labels such as `Investments/Zerodha/ContractNotes`,
  `Investments/Vested/Statements`, `Investments/CDSL/Statements` and
  `Bank/HDFC/CC-Transactions`. Register their actual Gmail IDs in
  `EmailLabels`. Use the same `is_pdf` and `is_email_notif` flags and
  independent checkpoints as Phase 2C. Consider `entity`, `sub_entity` and
  `document_type` for investment routing.
- Use a bounded backfill for older messages newly labeled. Plan a targeted
  replay for eligible existing registrations, including
  finalized `NO_PDF` records. Do not clear the table or reset all checkpoints.
- Keep passwords and label-specific S3 routes in SSM. Only `personal_finance/email_reader/`
  unlocks PDFs. Body-only routes should require no PDF password.

### 2B.3 — Route new document types

Extend the Email Reader write permissions, BookKeeper read permissions, S3
notification filters and SNS subscription filters for the approved prefixes
and file types. Reuse the current SNS topic and ingestion queue if their
filters cover the new paths. Route by document type before invoking a reader.
Test the existing PDF path and each new path independently.

### 2B.4–2B.5 — Parse and store investment activity

Add provider and document readers under
`personal_finance/book_keeper/statement_readers/readers/investments/` and register them in
[the reader registry](../personal_finance/book_keeper/statement_readers/api.py). Support CSV
or spreadsheet inputs where the inventory justifies them. Keep holdings
snapshots separate from posted transactions.

The [transaction model](../personal_finance/book_keeper/statement_readers/models/financial_transaction.py)
already supports `asset_name`, `isin`, `units` and `nav`. Evaluate nullable,
queryable source fields for these and for instrument type, ticker, trade
action, unit price, brokerage, taxes, trade ID, order ID, settlement date,
exchange, currency and exchange rate. Preserve decimal precision and the
original source fields.

Extend investment identity checks to include provider, account, instrument,
trade or execution ID, quantity and price where available. Preserve partial
fills. Version any new fingerprint algorithm so existing bank and card
identities continue to match on replay.

## Phase 2C — Email Reader implementation

**Target date — 26 December 2026, alongside Phase 2B.** Save one version 1
JSON file per eligible notification under the selected label's configured
S3 prefix. Keep changes within `personal_finance/email_reader/` and its tests.

### Implementation order

1. **Set the discovery contract.** Keep `event_type` set to
   `EMAIL_DISCOVERY` and allow an optional `label` for a single-label run.
   Check callers before making `has_attachment` mandatory. Today, omitting
   it starts a general scan. The proposed behaviour rejects an omitted flag
   to prevent an accidental historical scan.

   | `has_attachment` | Eligible label | Output | Checkpoint |
   |---|---|---|---|
   | `true` | `is_pdf = true` | PDF | `PdfProcessed`, `pdf_max_timestamp` |
   | `false` | `is_email_notif = true` | JSON | `Processed`, `max_timestamp` |

2. **Map labels to S3 before enabling discovery.** Keep the existing
   `[password, s3_prefix]` entries in the SSM `statement-passwords` parameter.
   For notification-only labels, use `{"s3_prefix": "<existing-prefix>"}`.
   Omit the password field entirely. Labels for the same institution and
   instrument can share a prefix. Check all eight notification routes against
   the intended folders and allowed write prefixes. The existing
   [settings loader](../personal_finance/email_reader/core/secrets.py)
   accepts both formats.
3. **Select eligible labels in [discovery](../personal_finance/email_reader/email_discovery.py).**
   Filter by connection, optional label and the corresponding Boolean flag.
   Both flags can be true. Neither scan should select a label with both
   flags false. Reject an explicitly requested ineligible label and fail
   closed on invalid configuration.
4. **Filter messages before registration.** Keep PDF detection for the PDF
   scan. Exclude PDFs from notification discovery so a dual-purpose label
   cannot register a statement as JSON. Initially support plain text, HTML
   and embedded logos. The Gmail reader currently withholds the body when
   a downloadable non-PDF file is present. Flag those cases for review
   without changing `gmail/` or recording a successful JSON export.
   Advance only the selected checkpoint after successful registration of
   the eligible messages for that label.
5. **Record the intended output in `EmailTransactions`.** Store
   `processing_type` as `PDF` or `NOTIFICATION` alongside `selected_label`.
   Keep actual attachment presence separate. Resolve overlapping labels
   before the conditional insert on `(connection_id, message_id)`. If routes
   conflict and no priority is configured, report a routing error. Scan
   order must never decide the folder.
6. **Reuse Stream and SQS delivery.** A DynamoDB insert queues the existing
   message identity. The Lambda recognizes extraction from the AWS records.
   If an explicit `EMAIL_EXTRACTION` marker is needed, add it to the SQS
   payload and continue accepting existing messages. Load the processing
   type from DynamoDB and preserve legacy behaviour for rows without it.
7. **Reserve and write the JSON file.** In
   [extraction](../personal_finance/email_reader/email_extraction.py), verify
   the message matches the requested output. Resolve `selected_label` to its
   SSM `s3_prefix`. Fail on a missing route. For new exports, use the local
   received date in [routing](../personal_finance/email_reader/core/routing.py)
   so historical messages land in the correct month. Append
   `transactions/YYYY/MMM/<message-key>.json` once. Reserve the destination
   and processing timestamp in DynamoDB before upload. Reuse both on retries,
   including existing reservations. Use `MailTextProcessor` for the headers
   and readable body, then mark extraction complete only after S3 succeeds.
8. **Verify the destination before backfill.** In `tests/email_reader/`,
   assert the full S3 key and JSON content for each supported message type.
   Cover shared prefixes, competing labels, missing routes, independent
   checkpoints, historical dates, month boundaries, duplicate delivery,
   upload failures, legacy rows and PDF regression cases. After approval,
   pilot one label with a bounded history and verify the resulting objects
   before expanding. A false `Processed` flag causes a full history scan
   even when `max_timestamp` is populated.

## Deferred work — Provisional notifications and reconciliation

### Parse alerts

Add `personal_finance/book_keeper/notification_readers/` for bank, card and investment email
content. Keep [notifications.py](../personal_finance/book_keeper/notifications.py) responsible
for AWS envelopes. Validate issuer and message type. Exclude OTPs, marketing,
payment reminders and unsuccessful attempts from provisional spending.

### Choose storage before implementing

**Recommended for review:** add `source.transaction_notifications` and keep
`source_tracker` exclusive to confirmed postings. Keep notification identity
stable across retries using the connection, Gmail message ID and event
position. Preserve the document revision and link a matched alert to
`source_tracker.source_record_id`.

Capture issuer, account or card reference, event timestamp and timezone,
amount, currency, direction, merchant, payment mode, external reference,
verification status, matched source record, match method and verification time.
Keep ingestion success separate from financial confirmation.

**Three-table alternative:** extend `bookkeeper_tracker` with document type
and `source_tracker` with source kind, verification status and a self-reference
to the confirmed posting. Existing statement rows remain confirmed. Every
consumer must then filter provisional and matched rows correctly. Decide
whether this trade-off is acceptable before adding a fourth table.

### Match in either arrival order

| Priority | Evidence | Decision |
|---|---|---|
| P0 | Issuer, account, UTR or RRN, currency, amount and direction | Match a single consistent candidate. |
| P1 | Card, authorization reference, currency and amount | Match only when unambiguous. |
| P2 | Account, direction, currency, amount, merchant and time window | Enable automatic matching only after validating accuracy per issuer. |
| P3 | Similar text and nearby posting date | Send for review. |
| P4 | Multiple plausible postings or conflicting references | Leave unresolved. Never choose arbitrarily. |

Run matching when either side arrives. Preserve both records. On confirmation,
mark the alert `MATCHED` and link it to the posting. Only unmatched eligible
`PROVISIONAL` alerts contribute to optional pending totals. Keep confirmed
totals independent. For example, a ₹2,499 purchase alert followed by its
₹2,499 statement entry contributes ₹2,499 once.

Test pending authorizations, reversals, refunds, foreign exchange differences,
late settlements, repeated same-value purchases, duplicate alerts, missing
alerts and alerts received after the statement. Never convert an unmatched
alert into a confirmed transaction merely because time has elapsed.

### Pilot, validate and backfill

Rehearse with a bounded issuer and date range. Verify replay creates no extra
postings, ambiguous matches stay unresolved, a matched alert stops contributing
to pending totals, and existing statement rows retain their checksums.
Compare confirmed counts and totals by account and currency before and after.
Review exceptions and the backup and rollback plan before expanding coverage.

## Decisions to carry into the next session

1. Which provider, document type and notification issuer should pilot first?
2. Should provisional notifications use a dedicated table or share the
   existing three-table model?
3. Where should holdings snapshots live, and which investment fields warrant
   typed columns?
4. Which issuer-specific matching windows and confidence requirements are
   safe to automate, and how should stale alerts be reviewed?
5. What schedule and historical backfill range should each discovery mode use?
   Verify the active scheduler before enabling new triggers.
