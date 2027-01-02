# Changelog

Notable changes to this project, newest first, with the pull request and the merge date. There are no releases yet.

## Not merged yet

### Known amounts in the holdings, and days without a statement

- **Holdings:** `v_holdings` shows the amount of a fund purchase or sale that CDSL prints without one. It comes from the newest
  calculation of the gains. Migration `0069`.
- **Checks:** the account balance counts the alerts of days that no statement covers, and a transfer that a person confirmed is
  not shown again. Migration `0068`.

### A database snapshot each month

- On the 25th at 03:30 India time, after the ledger run, a schedule takes a full snapshot of the database. It replaces the one
  of two months ago, so the last two months are kept. The automatic backups of the last 7 days do not change.

### Several accounts at one bank, and safer monthly runs

- **Accounts:** the ledger can keep two accounts or cards of one bank apart. List their last four digits in
  `ledger.account_numbers`. With one account at each bank nothing changes. Migrations `0066` and `0067` add this, and a check
  that shows a number nobody listed.
- **Ledger runs:** a start that finishes an old run now also adds what arrived since. Before, those rows waited for one more start.
- **Email scans:** after the new emails, each scan looks back 90 days with the time that is left, so an email that gets its label
  late is found. One email that cannot be read no longer holds back the others of its label.
- **Alerts:** an alert is saved only if Gmail confirmed its sender. For a forwarded alert, the result from before the forwarding
  also counts.
- **Alarms** can send an email. See [Emails](docs/monitoring.md#emails).
- **Migrations:** the runner accepts only known kinds of statements.
- **Dependencies:** `uv.lock` fixes every version for the tests and the Lambda packages. Three unused packages are gone.
- Pull requests are also checked with Ruff and mypy.

### Names of employers in the salary views

- Migration `0065` adds `source.employers`. A person types the names in the database, and the salary views show them.
- A salary line can be stored without an amount for the year to date, because some slips do not print one.

### README for engineers

- The [README](README.md) starts with the problem, and shows how the design handles failures, what each decision costs and what
  would change at a larger scale.
- It has a logo, and badges for the test result and the coverage on `dev`, the versions, the code style and the license.
- The test workflow measures coverage when every area runs, and includes the PostgreSQL checks. A merge to `dev` updates the
  badge.

### Alert templates in one file for each bank

- `notification_processor.py` of the Email Reader is now the folder `file_processor/notifications/`. The templates, the
  accepted emails and the saved fields did not change.

### One monthly run on the 25th (#57)

- The scans of all statements and alerts moved from the 1st to the 25th at 02:00 India time, when the statements and card
  bills for the month before have normally arrived.
- The ledger now starts by itself, on the 25th at 02:45. Before, a person had to start it.

### Documentation that matches the system (#54)

- The [architecture](docs/architecture.md) and the [data model](docs/data-model.md) describe what is live on `dev`, with new
  diagrams. Each module has a README, and the [ledger](docs/lld/ledger.md) and the [gains](docs/lld/investment-gains.md) have
  low-level designs.
- [One page of proposals](docs/proposals.md) replaces the pages of each phase. The dashboard is next.

### Smaller modules for Gmail and the CDSL statement

- The [CDSL reader](personal_finance/book_keeper/statement_readers/readers/cdsl_cas) is now a package with a module for each
  part of the statement. The [Gmail reader](personal_finance/email_reader/gmail) keeps the Gmail operations, and separate
  modules send the requests, follow the pages and find the attachments.
- Nothing changes in what they read, save or refuse.

### Delete a stack safely

- **Delete CloudFormation Stack** now works for the stacks of this project. It only lists the contents unless the preview
  option is off, and it refuses the stacks with files, the database and the email tables.

### One deployment workflow for every Lambda

- **Deploy Personal Finance Lambda** deploys the Email Reader, BookKeeper, the ledger, or all of them. It can also only
  preview the changes. A new Lambda no longer needs its own workflow.
- It replaces the three workflows that each deployed one Lambda.

## January 2027

### Investment gains (#50 to #53, #55, 2027-01-01)

- `python -m ledger.calculate_gains` calculates the cost and gain of each sale, first bought and first sold. It compares the
  units and the cost that are left with CDSL, and saves nothing without `--save`.
- Migration `0062` adds typed purchases and sales, `0063` official fund prices, and `0064` the tables for gains.

### S3 folders of labels (#48, #49, 2027-01-01)

- The S3 folder of a label comes from `s3_path` in the `EmailLabels` table, which has point-in-time recovery.
- Zerodha and Vested emails can have their own folders. The shared folder still works.

### Credit limits (#47, 2027-01-01)

- The HDFC, ICICI and SBI Card readers store the printed credit limit. The checks use it before a typed one.

### Alarms and dashboard (#45, #46, 2027-01-01)

- A new stack shows what failed, and why, in the Email Reader, BookKeeper and the ledger. See [Monitoring](docs/monitoring.md).
- Both queues give a message three attempts within ten minutes. The third failure raises the alarm.
- BookKeeper has 1,024 MB of memory instead of 512, and handles five messages at once instead of 20. Aurora pauses after 5
  minutes instead of 10.

## December 2026

### Monthly views, repeated alerts and yearly NPS exports (#44, 2026-12-31)

- Migration `0061` adds monthly and yearly summaries, and a yearly sheet with a column for each month.
- A payment that the bank announces twice counts once until its statement arrives (`0060`).
- BookKeeper reads the yearly NPS export, with schemes that were merged into another one.

### Salary, loan and refunds in the ledger (#43, 2026-12-31)

- New stages match each salary with its payslip, split loan instalments, and link refunds to their purchase (`0059`).
- Migration `0058` adds `ledger.v_checks`. A check without data says `NOT CHECKED`.

### Assets in the ledger (#42, 2026-12-31)

- The stage `fill_assets` adds what was bought and sold, from gold to broker cash, and links it to its payment. Links are
  suggestions until a person confirms them.
- Units are compared with CDSL and NPS. Differences are reported and never adjusted.
- The interest inside returned SBI sweep deposits is estimated and counted as income.
- Migrations `0054` to `0057` support this.

### Ledger job (#36, #38 to #41, 2026-12-31)

- A Lambda fills the ledger from bank, card and alert rows: it joins alerts with statements, pairs transfers and card bills,
  applies approved rules, and follows cash and fixed deposits.
- Each stage saves its work and its progress together, so a failed run continues where it stopped.
- One unusual record does not stop a run. It waits as an open record. Equal payments on one day are joined with their alerts.
- Migrations `0052` and `0053` belong to this job. **Invoke Scheduled Event** replaces Invoke Email Discovery.

### Logs of BookKeeper (#37, 2026-12-31)

- BookKeeper logs every run.

### Ledger and analytics tables (#34, #35, 2026-12-30)

- Migrations `0030` to `0043` add categories, rules, transactions, cash, deposits, accounts, assets, dues and links.
  `0044` to `0046` add the first reporting views, and `0047` to `0051` close the gaps of a review.
- An alert and its statement row share one transaction, so nothing counts twice.
- Every change of a category or a rule is recorded. Money that was written off counts as an expense.

### Source checks (#31, #32, 2026-12-30)

- A `quality` schema compares balances between statements, missing months, card payments, salary and card limits.
- A pull request to `dev` deploys these checks. Files that did not change are skipped.
- The SBI Card reader accepts statements with a merchant EMI, and keeps those lines in the metadata as `emi_notes`.
- BookKeeper reads the NPS portal exports of the current year for both tiers. Migrations `0028` and `0029` add them, and switches
  between schemes.

### Safer changes (#26 to #29, 2026-12-30)

- The migration runner stops at the first failure. A migration that updates rows, changes a column type or contains procedural
  code must say so in a `-- Reviewed:` comment.
- Black and isort format the code, and every pull request is checked for real data.
- Tests pin the stored fingerprints, hashes and document keys.

### Scheduled discovery (#25, 2026-12-30)

- EventBridge schedules for each label. Two are on: all statements and all alerts, on the 1st of each month.
- A workflow sends any of these events by name.
- The ICICI card reader knows a fourth font, and the HDFC Bank reader accepts a negative balance.

### Loan, holding changes and older statements (#24, 2026-12-29)

- Migration `0026` adds a loan schedule, and `0027` opening holdings, splits, bonuses and demergers.
- The HDFC Bank reader accepts a month without transactions. The Email Reader accepts older SBI Card files.

### Vested (#23, 2026-12-29)

- A reader for order, dividend and deposit emails. It refuses an email that leaves out an order.
- Migration `0025` adds the movements of the US account, with views for units and cash.

### Metals, bonds, provident funds and share plan (#21, #22, 2026-12-29)

- Migration `0021` adds gold and silver, `0022` bonds, `0023` PPF and EPF, and `0024` shares bought through an employer.
- Review queries suggest the bank row of a payment and list what is missing.

### Salary slips (#20, 2026-12-29)

- A reader for four layouts stores each earning, deduction and employer contribution, and refuses totals that do not agree.
- Migration `0020` adds the rows, with views by month and year. A command checks slips before it uploads them.

### Investment documents (#18, #19, 2026-12-28 to 2026-12-29)

- Readers for the Zerodha Funds Ledger and contract notes, CDSL statements, Coin emails, and NPS statements of both tiers. Each
  one checks its rows against the printed totals.
- Migrations `0014` to `0019` add a document key and the tables for orders, trades, charges, holdings and pension rows.
- Other PDFs under these labels go to an `unsupported/` folder.
- Discovery paces its Gmail requests, and an interrupted scan can be resumed.

### Transaction alerts (#16, #17, 2026-12-27 to 2026-12-28)

- **Breaking:** `EMAIL_DISCOVERY` needs a Boolean `has_attachment`, and every label needs `is_pdf` and `is_email_notif`.
- The Email Reader turns bank and card alerts of eight labels into version 3 JSON. Messages that are not a transaction get the
  final result `EXCLUDED`. Receipt months use Indian time.
- A child label wins over its parent, and conflicting labels fail.
- BookKeeper saves each alert once in `source.transaction_notifications`, apart from statement rows. Changed content is rejected
  for review.
- Migrations `0009` to `0012` add the alert table and `document_type`. `0013` limits `v_statement_summary` to statements. Do not run
  `0007` after it.

### Tests and workflow (#15, 2026-12-25)

- Pull requests run the affected tests and build the Lambda packages. Merges to `dev` run everything.
- Tests cannot use the network. All eight statement readers pass the same set of checks.

### Project documentation (#14, 2026-12-25)

- README, architecture, data model, decision records, roadmap, license, contributing guide, and issue and pull request forms.

### Repository restructure (#13, 2026-12-24)

- All modules moved under `personal_finance/`, and migration tests under `tests/`.
- Migrations are selected by their content, so a moved file does not run again.

### Saving statements (#12, 2026-12-24)

- BookKeeper saves a statement and its rows in one transaction, and waits for a paused database.
- Claims stop two workers from saving the same file. Duplicates are found by filename, content and PDF hash, and a conflicting
  version is rejected for review.
- Applied migrations are recorded with their checksums, and destructive statements are rejected.

### Aurora (#10, #11, 2026-12-13)

- An Aurora PostgreSQL Serverless v2 stack, the migration runner and the first `source` tables.
- A Data API client for BookKeeper, and an EventBridge event bus.

### Email Reader (#7 to #9, 2026-12-08 to 2026-12-12)

- Gmail discovery with a checkpoint for each label, PDF extraction, and upload to S3.
- DynamoDB Streams and an extraction queue, so that one failed email is tried again on its own.
- Failure logs with fixed reason codes, and the first tests.

## October 2026

### BookKeeper (#5, #6, 2026-10-16 to 2026-10-17)

- The BookKeeper package and Lambda, which receives S3 notifications through SQS.

### Messaging and storage (#2, #3, 2026-10-16)

- SNS topic, SQS queue with a dead-letter queue, and notifications for new PDF files in S3.

### Statement readers and network (#1, 2026-10-16)

- Readers for four bank account and four credit card formats.
- Network and S3 stacks with their deployment workflows.
