# Data model

Two databases hold different kinds of data. DynamoDB tracks which emails were
found and extracted. Aurora PostgreSQL holds statements and their transactions.
This document covers what is stored, and what stops it from being wrong.

## Layers

| Layer | Purpose | Status |
|---|---|---|
| **Source** | What each statement says, unchanged | Deployed |
| **Ledger** | What the transactions mean, with transfers matched | Planned |
| **Analytics** | Summaries for reporting | Planned |

Source rows are kept as evidence. Categories and corrections belong in later
layers, so a mistake there never changes the original record.

## Aurora: `source` schema

```mermaid
erDiagram
    bookkeeper_tracker ||--o{ source_tracker : "contains"
    bookkeeper_tracker |o--o{ bookkeeper_tracker : "duplicate of"
    bookkeeper_messages }o..o{ bookkeeper_tracker : "refers to"
    bookkeeper_tracker ||--o| transaction_notifications : "contains"
    source_tracker |o--o{ transaction_notifications : "confirms"

    bookkeeper_messages {
        text sqs_message_id PK
        text processing_status
        uuid processing_token
        int receive_count
        jsonb statement_revisions
    }
    bookkeeper_tracker {
        uuid statement_uuid PK
        text s3_bucket UK
        text s3_key UK
        text s3_version_id UK
        text document_type
        text status
        uuid claim_token
        timestamptz lease_expires_at
        text statement_fingerprint
        text pdf_sha256
        uuid duplicate_of FK
    }
    source_tracker {
        bigint source_record_id PK
        uuid statement_uuid FK
        text source_row_locator
        text transaction_hash
        date transaction_date
        text direction
        numeric amount
        text currency
        jsonb raw_fields
    }
    transaction_notifications {
        uuid notification_id PK
        uuid document_id FK
        text message_key UK
        date transaction_date
        text direction
        numeric amount
        text currency
        text verification_status
        bigint matched_source_record_id FK
    }
```

Only the main columns are shown. The dotted line is a reference by S3 identity,
not a foreign key.

| Table | One row is |
|---|---|
| `bookkeeper_messages` | A message delivered to BookKeeper |
| `bookkeeper_tracker` | One version of a statement or alert file, with its processing state |
| `source_tracker` | One transaction as printed on a statement |
| `transaction_notifications` | One email alert, kept apart from confirmed transactions |

`transaction_notifications` and `document_type` come from
[migrations](../personal_finance/data-auto-deploy/sql/source) `0009` to `0012`.
They are **deployed** to dev. An alert is always `PROVISIONAL`.
Matching alerts to statements is planned.

A statement moves from `IN_PROGRESS` to `COMPLETED`, `DUPLICATE`, `FAILED` or
`RETRYABLE_FAILED`. Either failed state can be claimed again.

The view `v_statement_summary` compares saved totals with printed totals. It is
**implemented** in
[migration 0007](../personal_finance/data-auto-deploy/sql/source/0007_create_statement_summary.sql),
but not confirmed as deployed. Migration `0013` replaces it, or creates it if it
is missing, and leaves out email alerts. Do not run `0007` after `0013`.

## DynamoDB

| Table | Key | Holds |
|---|---|---|
| `EmailLabels` | Connection and label ID | The labels to scan and their checkpoints |
| `EmailTransactions` | Connection and message ID | Message details and extraction state |

DynamoDB fits here because the lookups are by key, and its stream starts
extraction for each new email.

## Identity

One identifier is not enough, because each answers a different question. See
[decision 0005](adr/0005-statement-identity.md) for the reasoning.

| Question | Identifier |
|---|---|
| Is this the same delivery? | SQS message ID |
| Is this the same file version? | S3 bucket, key and version |
| Is this the same file under another name? | SHA-256 of the PDF |
| Are these the same transactions in a different PDF? | Fingerprint of the ordered rows |
| Could this be a new version of a saved statement? | Filename |
| Is this the same row? | Statement and row position |
| Is this the same email alert? | Message key, from the connection and message ID |

When a statement matches one already saved:

| Match | Result |
|---|---|
| Same PDF | Linked as a duplicate |
| Same transactions and statement details | Linked as a duplicate |
| Same filename or transactions, but something else differs | Rejected as a conflict for review |

An alert with a saved message key is linked as a duplicate if its content is the
same, and rejected as a conflict if it differs.

**Transaction hashes can repeat.** Two equal payments on one day have the same
hash and are both real, so the hash is indexed for searching but is not unique.

## Rules and what enforces them

| Rule | Enforced by |
|---|---|
| A file version has one statement record | Unique constraint |
| Only one completed statement per filename, fingerprint or PDF in a bucket | Three partial unique indexes |
| A row position appears once per statement | Unique constraint |
| An email alert is saved once | Unique message key |
| A duplicate points to another statement and cannot receive rows | Check constraint and trigger |
| Only the current claim holder can save | Claim token and lease, checked inside the transaction |
| A statement and its rows are saved together or not at all | One database transaction |
| Amounts are finite and not negative | Check constraint; `direction` holds debit or credit |
| BookKeeper cannot change or delete saved rows | Database permissions for `bookkeeper_writer` |
| Totals agree with the printed statement | Reader code only, and [not for every layout](architecture.md#known-limitations) |

Source: [migrations](../personal_finance/data-auto-deploy/sql/source),
[aurora_writer.py](../personal_finance/book_keeper/database_writer/aurora_writer.py)

**Why several layers of protection?** Leases stop two workers handling the same
file. Database locks stop two different files with matching contents from being
saved together. Unique indexes catch anything the first two miss.

## Money

Amounts are `Decimal` in Python and `numeric` in PostgreSQL. They are sent to the
database as text, so no value passes through a float. The separate `to_dict`
output uses floats and is not used for saving.

Source: [serialization.py](../personal_finance/book_keeper/database_writer/serialization.py)

## Schema changes

Migrations are numbered SQL files. Each applied file is recorded with its
checksum in `deployment.schema_migrations` and can never be edited afterwards.
See the [contributing guide](../CONTRIBUTING.md#change-the-database-schema).

## Known limitations

- **Reused filenames cause conflicts.** If a bank gives different statements the
  same filename, the later one is rejected for review.
- **Conflicts have no review screen.** They must be investigated in the database.
- **Totals are not checked by the database.** It relies on the reader.

## Planned: ledger

Adding up source rows would overstate spending, because one event can appear in
several statements.

| Event | How it is counted twice | What the ledger must do |
|---|---|---|
| Credit card payment | Purchases on the card, then the payment from the bank | Match the payment to the card |
| Transfer between own accounts | A debit in one account and a credit in another | Match both sides |
| Money sent to a broker | The transfer, then the purchase | Separate funding from investing |
| Refund | A purchase and a later credit | Link the refund to the purchase |

Foreign currency also needs the original amount and exchange rate.
