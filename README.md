# Personal Finance

Bank and credit card statements arrive by email as PDFs, each with its own
layout and often a password. This project collects them from Gmail, extracts and
checks the transactions, and saves them to a PostgreSQL database without saving
the same statement twice.

**Status:** the ingestion pipeline is deployed on AWS and processes real
statements for one person. Discovery is started manually. Scheduling, a ledger
and reporting are not built yet.

## Architecture

```mermaid
flowchart TD
    trigger["Manual EMAIL_DISCOVERY event"] --> discover

    subgraph reader["Email Reader Lambda"]
        discover["Discover messages"]
        dispatch["Queue extraction"]
        extract["Unlock and export"]
    end

    gmail["Gmail"] --> discover
    gmail --> extract
    discover --> emails[("DynamoDB: EmailTransactions")]
    emails -->|"DynamoDB Streams"| dispatch
    dispatch --> work["SQS: extraction queue"]
    work --> extract
    extract --> bucket[("S3: versioned bucket")]
    bucket -->|"Statement PDFs only"| topic["SNS topic"]
    topic --> intake["SQS: ingestion queue"]
    intake --> keeper["BookKeeper Lambda"]
    bucket --> keeper
    keeper -->|"RDS Data API"| aurora[("Aurora PostgreSQL")]
```

1. **Discover.** The Email Reader scans watched Gmail labels and records each
   message once in DynamoDB. A checkpoint for each label limits later scans.
2. **Extract.** Each new record becomes a queued task. The same Lambda downloads
   the email, unlocks its PDFs and writes them to S3.
3. **Ingest.** A new statement PDF notifies BookKeeper through SNS and SQS.
   BookKeeper selects a reader, validates the transactions and saves the
   statement in one database transaction.

Both SQS queues move a message to a dead-letter queue after five failed
attempts. Returning it to the queue is a manual step.

## Engineering highlights

**Repeated deliveries do not save a statement twice.** SQS can deliver a message
more than once, and two workers can receive the same document. A worker must
hold a claim token with a three-minute lease to save a statement. If it loses
the claim, its transaction rolls back.
([aurora_writer.py](personal_finance/book_keeper/database_writer/aurora_writer.py))

**A duplicate and a correction are treated differently.** The same statement can
arrive under another name, or with different contents under the same name.
BookKeeper compares the S3 version, filename, extracted content and PDF hash.
Copies are linked to the original, and conflicting versions are rejected for
review.
([migration 0008](personal_finance/data-auto-deploy/sql/source/0008_statement_identity_and_message_trace.sql))

**Identical transactions are kept.** Two equal payments on the same day can both
be real. Rows are identified by their position in the statement, not by a hash of
their contents.
([migration 0003](personal_finance/data-auto-deploy/sql/source/0003_create_source_tracker.sql))

**Unclear statements are rejected.** Exactly one reader must recognize a
document. Readers then check the extracted rows against totals or balances
printed on the statement.
([reader registry](personal_finance/book_keeper/statement_readers/registry/reader_registry.py),
[readers](personal_finance/book_keeper/statement_readers/readers))

**The database can pause when idle.** BookKeeper waits up to 90 seconds for it to
resume, but keeps 30 seconds of its run time for processing. If the database is
not ready, the message returns to the queue.
([lambda_handler.py](personal_finance/book_keeper/lambda_handler.py))

**Migrations are checked before they run.** The runner records a checksum for
each file, takes a database lock and rejects edited files. It also parses the SQL
to reject direct statements that would delete stored data.
([deploy.py](personal_finance/data-auto-deploy/deploy.py))

## Implementation status

| Capability | Status |
|---|---|
| Gmail discovery and PDF extraction | Deployed, Tested |
| Statement ingestion with duplicate handling | Deployed, Tested |
| Bank account readers: HDFC, ICICI, SBI | Deployed, Tested |
| Bank account reader: Bank of Baroda | Deployed; its only test needs a private statement and is off by default |
| Credit card readers: Federal (Scapia), HDFC, ICICI, SBI | Deployed, Tested |
| Migration runner and its SQL checks | Deployed, Tested |
| Export of email bodies to S3 as JSON | Implemented, Tested; not loaded into the database |
| Scheduled discovery | Planned |
| Investment statements and transaction alerts | Planned; see the [proposal](docs/proposal.md) |
| Ledger, analytics and receipts | Planned |

**Deployed** is confirmed by the maintainer and cannot be verified from this
repository. **Tested** means automated tests pass using fakes and mocks. They do
not run against AWS, Gmail or a real PostgreSQL database, so the SQL inside
migrations is not covered.

## Design trade-offs

| Decision | Benefit | Cost |
|---|---|---|
| Aurora Serverless v2 that pauses when idle | Chosen to keep costs low for light use | The first request after a pause has to wait, so BookKeeper needs readiness and retry logic |
| Extraction through DynamoDB Streams and SQS, separate from discovery | One failed email is retried without repeating the scan | More components to operate, and every step must tolerate repeated delivery |
| A small custom migration runner | The simplest option at the time, with safety checks specific to this project | It must be maintained here, and has fewer features than Alembic or Flyway |

## Technology

- **Application:** Python 3.14, pdfplumber, pypdf, boto3 and the Gmail API
- **AWS:** Lambda, DynamoDB, S3, SNS, SQS, Aurora PostgreSQL Serverless v2, SSM
  Parameter Store and Secrets Manager
- **Delivery:** CloudFormation and GitHub Actions

## Getting started

You need Python 3.14 and pip 25.1 or later. In a virtual environment, from the
repository root:

```shell
python -m pip install -e . --group email-reader-test --group schema-test
python -m pytest --ignore=tests/email_reader/test_gmail_cli.py
```

The tests need no AWS or Gmail access. The ignored file imports local helpers
that are not in Git, so it fails in a fresh clone. There is no local version of
the full pipeline. See [CONTRIBUTING.md](CONTRIBUTING.md) for full setup.

## Known limitations

- **No automated test runs.** GitHub Actions checks that the Lambda packages can
  be imported but does not run the test suite.
- **No alarms or dashboards.** Failed messages must be found by checking the
  queues and logs.
- **Permanent failures are retried.** An unsupported statement is attempted five
  times before it reaches the dead-letter queue.
- **A failed migration does not stop later ones** in the same run.
- **One user and one environment.** Storage paths are fixed for one person, and
  some workflows support only the development environment.
- **Unlocked PDFs are stored in S3.** The [security policy](SECURITY.md) covers
  this and other security gaps.

## Project documents

- [Changelog](CHANGELOG.md)
- [Contributing guide](CONTRIBUTING.md)
- [Security policy](SECURITY.md)
- [Investment and alerts proposal](docs/proposal.md)

## License

All rights reserved. The code is published for viewing and reference only. See
[LICENSE](LICENSE).
