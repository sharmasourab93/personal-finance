# Investments

**Phase 2B. Status: next, discovery not finished.** See [all proposals](README.md).
Live access, deployment and backfills require separate approval.

## Where to resume

Start Phase 2B with **2B.1 — Inventory the available evidence** before
choosing tables or building readers.

1. Refresh the Gmail inventory for Zerodha, Paytm Money, Angel One, Vested,
   CDSL, CAMS, KFintech and other investment providers. Group by provider,
   document type, format, date range and whether a password is needed.
   Separate contract notes, cash ledgers, holdings, trade confirmations
   and link-only messages.
2. Produce a provider and format matrix, anonymized parser fixtures and a
   field mapping. Pick one investment provider for a pilot. Review the open
   decisions below before changing the database.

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

1. [Email discovery](../../personal_finance/email_reader/email_discovery.py) reads the watched
   DynamoDB `EmailLabels` for the connection, optionally scoped to one label.
   `has_attachment` is required. `true` selects PDFs and `false` selects
   notifications. Each scan has its own timestamp checkpoint.
2. `EmailTransactions` registers each `(connection_id, message_id)` once.
   DynamoDB Streams sends inserts to the Email Reader dispatcher, which
   enqueues extraction in SQS. The same Lambda consumes that queue.
   Registering a second label or rediscovering an existing email does not
   create another insert.
3. [S3 notifications](../../infra/cfn/s3.yml) cover statement PDFs and notification
   JSON. SNS forwards them to the [BookKeeper SQS queue](../../infra/cfn/sqs.yml).
   The [statement extraction service](../../personal_finance/book_keeper/statement_readers/statement_extraction_service.py)
   accepts PDFs only, and has no investment readers.
4. BookKeeper records deliveries in `source.bookkeeper_messages`, document
   revisions in `source.bookkeeper_tracker` and confirmed postings in
   `source.source_tracker`. Preserve the duplicate protections in
   [migration 0008](../../personal_finance/data-auto-deploy/sql/source/0008_statement_identity_and_message_trace.sql).
   Keep `(statement_uuid, source_row_locator)` unique. A transaction hash
   can legitimately repeat within a statement.

## 2B.2 — Configure discovery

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

## 2B.3 — Route new document types

Extend the Email Reader write permissions, BookKeeper read permissions, S3
notification filters and SNS subscription filters for the approved prefixes
and file types. Reuse the current SNS topic and ingestion queue if their
filters cover the new paths. Route by document type before invoking a reader.
Test the existing PDF path and each new path independently.

## 2B.4–2B.5 — Parse and store investment activity

Add provider and document readers under
`personal_finance/book_keeper/statement_readers/readers/investments/` and register them in
[the reader registry](../../personal_finance/book_keeper/statement_readers/api.py). Support CSV
or spreadsheet inputs where the inventory justifies them. Keep holdings
snapshots separate from posted transactions.

The [transaction model](../../personal_finance/book_keeper/statement_readers/models/financial_transaction.py)
already supports `asset_name`, `isin`, `units` and `nav`. Evaluate nullable,
queryable source fields for these and for instrument type, ticker, trade
action, unit price, brokerage, taxes, trade ID, order ID, settlement date,
exchange, currency and exchange rate. Preserve decimal precision and the
original source fields.

Extend investment identity checks to include provider, account, instrument,
trade or execution ID, quantity and price where available. Preserve partial
fills. Version any new fingerprint algorithm so existing bank and card
identities continue to match on replay.

## Open decisions

1. Which provider and document type should pilot first?
2. Where should holdings snapshots live, and which investment fields warrant
   typed columns?
3. What schedule and historical backfill range should each discovery mode use?
   Verify the active scheduler before enabling new triggers.
