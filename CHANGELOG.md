# Changelog

Notable changes to this project. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

There are no releases yet. Changes are listed under **Unreleased** and grouped
by merged pull request, newest first. Dates are merge dates.

## [Unreleased]

### Documentation

- Documented the Phase 2C Email Reader plan for routing notification JSON
  to the correct S3 folder alongside Phase 2B.

### Test workflow and stronger tests (#15, 2026-12-25)

#### Added

- A workflow that runs the affected tests on pull requests, and all tests on
  merges to `dev` and manual runs. It also builds both Lambda packages.
- A block on network access in every test.
- The same set of checks for all eight statement readers, and an in-memory
  database for BookKeeper tests.

#### Changed

- Renamed `tests/statement_readers` to `tests/book_keeper`.
- Tests now run from a fresh clone without extra options.

#### Removed

- Two unused modules: `credit_card_transactions.py` in BookKeeper and
  `observability.py` in the Email Reader.

### Project documentation (#14, 2026-12-25)

#### Added

- Project README, architecture and data model documents, architecture decision
  records and a roadmap.
- License notice, security policy, contributing guide and this changelog.
- Issue forms and a pull request template.
- A guide for coding agents, and Claude Code and Codex settings intended to keep
  them away from private local files.

#### Removed

- The unused `.aiignore` file.

### Repository restructure (#13, 2026-12-24)

#### Added

- Migration selection by file content, so moving SQL files does not run them
  again.
- A shared check that each built Lambda package can be imported before it is
  deployed.

#### Changed

- Moved the Email Reader, BookKeeper and migration runner under
  `personal_finance/`, and migration tests under `tests/`.

### Statement ingestion into Aurora (#12, 2026-12-24)

#### Added

- BookKeeper now saves statements and their transactions to Aurora in one
  database transaction. Before this, the database writer was a placeholder.
- Message tracking and statement claims with expiring leases, so repeated or
  concurrent deliveries do not save a statement twice.
- Duplicate detection by filename, content and PDF hash. A conflicting revision
  is rejected for review instead of replacing the original.
- A statement summary view that compares extracted totals with printed totals.
- Migration history with checksums, plus checks that reject destructive
  statements.
- Reviewed tools for recovering a statement and removing known duplicates.

#### Changed

- BookKeeper waits for a paused Aurora database to resume before processing.

#### Removed

- PDF password handling in BookKeeper. Only the Email Reader unlocks PDFs.

#### Security

- BookKeeper no longer prints extracted statement data to its logs.

### Database connection and event bus (#11, 2026-12-13)

#### Added

- An Aurora Data API client for BookKeeper, with its connection settings stored
  in SSM.
- An EventBridge event bus and an optional schedule placeholder, which is
  disabled and does not trigger discovery.
- A workflow for deleting CloudFormation stacks.

### Aurora database (#10, 2026-12-13)

#### Added

- An Aurora PostgreSQL Serverless v2 stack.
- An on-demand SSM tunnel for local database access.
- The migration runner, its workflow and the first `source` tables.

### Queued email extraction (#9, 2026-12-12)

#### Added

- A dedicated extraction queue with a dead-letter queue.
- Export of email bodies without attachments to S3 as JSON.

#### Changed

- DynamoDB Streams now queues extraction tasks instead of running extraction
  directly.

### Email Reader tests and diagnostics (#8, 2026-12-11)

#### Added

- The Email Reader test suite.
- Structured failure logging with fixed reason codes.

### Email Reader (#7, 2026-12-08)

#### Added

- Gmail discovery with a checkpoint for each label.
- PDF extraction, unlocking and upload to S3.
- DynamoDB tables for watched labels and discovered messages.
- Deployment workflows for the Lambda, its tables and its secrets.

### BookKeeper deployment (#6, 2026-10-17)

#### Added

- The BookKeeper Lambda stack and its deployment workflow.

### BookKeeper package (#5, 2026-10-16)

#### Added

- A Lambda handler for S3 notifications delivered through SQS.

#### Changed

- Moved the statement readers into the `book_keeper` package.

### Statement notifications (#3, 2026-10-16)

#### Added

- Optional VPC endpoints for SNS and SQS.

#### Changed

- Notifications are now limited to PDF files under the statements path.

### Messaging infrastructure (#2, 2026-10-16)

#### Added

- SNS topic and SQS queue stacks with deployment workflows. The queue has a
  dead-letter queue.
- S3 upload notifications delivered through SNS to SQS.

### Statement readers and base infrastructure (#1, 2026-10-16)

#### Added

- Readers for four bank account and four credit card formats.
- Network and S3 stacks with deployment workflows.
