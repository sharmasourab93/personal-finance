# Changelog

Notable changes to this project. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

There are no releases yet. Changes are listed under **Unreleased** and grouped
by merged pull request, newest first. Dates are merge dates.

## [Unreleased]

### Documentation that matches the system

- The documents now say what is live on `dev`: the ledger, scheduled scans, investment records, alarms and gains.
- The [architecture](docs/architecture.md) is the high-level design, with new diagrams. The
  [data model](docs/data-model.md) is sorted by area, with diagrams of the ledger and the gains.
- Decision records `0006` to `0008` explain the ledger job, why evidence and meaning are apart, and why a person starts
  the calculation of gains.
- The architecture page has a section on monitoring and observability, with the plan for emails through SNS.
- Each module under `personal_finance/` has a README that introduces it.
- Two finished reports moved to `docs/history/`.

### Calculation of gains

- `python -m ledger.calculate_gains` calculates the cost and gain of each sale of funds, shares, bonds and US shares.
  The units that were bought first in an account are sold first. It compares the units and the cost that are left with
  CDSL, and gives a reason when something is not proven. It saves nothing without `--save`, and nothing when the result
  has not changed.

### Tables for gains

- Migration `0064` adds the tables for the cost and gain of each sale, the accounts that hold units, the totals of
  official reports and the closed years. The job can only add to its own three tables. Nothing fills them yet.

### Future proposals

- [One page](docs/proposals/future-proposals.md) describes what can follow the ledger: analytics, which starts with a
  Money page and can answer questions in plain words, the yearly figures for the tax adviser, and a monthly AI audit that
  changes nothing without an approval. For taxes, our gains, the broker reports and the AIS stand side by side.

### Official fund prices

- Migration `0063` adds `source.fund_prices`. `python -m ledger.load_prices` fills it from the price history of AMFI,
  for every fund that was held. It saves nothing without `--save`, and nothing when a file is not complete.

### Design for investment gains

- A [proposal](docs/proposals/investment-gains.md) describes how the cost, gain and fees of each sale will be calculated
  and proven, and how a financial year is closed. Its base is the purchases and sales that are kept by hand.

### Folders for Vested and Zerodha emails

- The emails of Zerodha and of Vested can have their own S3 folders, `statements/investments/zerodha` and
  `statements/investments/Vested`. They are saved there by year and month, and BookKeeper reads them from there. The
  shared folder `statements/investments` still works.

### Purchases and sales of investments

- Migration `0062` adds `source.investment_transactions` for purchases and sales of funds and shares that are typed by
  hand, with the proof of each row. `source.v_investment_returns` gives the gain and the return of each one that is
  completely sold. The ledger does not read them yet.

### S3 folder of each label

- The Email Reader takes the S3 folder of a label from `s3_path` in the `EmailLabels` table, and no longer from SSM.
  The statement passwords parameter needs only `"label": "password"`. Older entries with a path still work, and their
  path is ignored.
- The script that publishes the passwords says whether the JSON is invalid or which entries have a wrong format. It
  never prints a label or a password.
- `EmailLabels` has point-in-time recovery.

### Credit limits

- The HDFC, ICICI and SBI Card readers store the printed credit limit of each statement. `quality.v_findings` uses it
  before a limit that was typed into `card_limits`. The older HDFC layout has no limit yet.

### Alarms and dashboard

- A new stack holds one failure alarm for each of the Email Reader, BookKeeper and the ledger. It searches the logs and
  names the reason and the email, file or run that failed. Other alarms watch dead-letter queues, stuck queues, lost
  schedules and a stopped ledger. See [Monitoring](docs/monitoring.md). The alarms send no messages yet.
- The extraction queue and the BookKeeper queue give a message three attempts within ten minutes. Before, they gave two
  and five. The third failure raises the alarm.
- A document has one minute after Aurora is awake. BookKeeper has 1,024 MB of memory instead of 512, and handles five
  messages at once instead of 20, because the account can run only ten functions.
- BookKeeper connects on its first message instead of while it loads, so a failed start names the reason and the file.
- Aurora pauses after 5 minutes without use instead of 10, to lower its cost.

### Yearly NPS exports

- BookKeeper reads the portal export of a completed financial year for Tier I. Its tables can continue on the next
  page. A scheme that is merged into another one is stored as `switch_out` and `switch_in`, and must end with zero
  units.

### Monthly views and repeated alerts

- A payment that the bank announces twice counts once until its statement arrives. Migration `0060` leaves an
  alert that is marked as a suspected duplicate out of the totals. The job now also marks the second alert of a
  standing instruction that has no reference. Nothing is removed, and a person can set the mark to `ignored`.
- Migration `0061` adds `analytics.v_monthly_summary`, `v_yearly_summary` and `v_yearly_sheet`, which has a column
  for each month and the lines of the payslips.

### Gaps in the ledger

- Own transfers and card bills are paired by the same reference number first. Equal transfers on one day are no
  longer left open.
- The new stage `match_income_and_loan` matches each salary with its payslip, and splits each loan instalment into
  principal, interest and fee.
- The new stage `match_refunds` links a refund to its purchase. Migration `0059` lets it lower the category of that
  purchase in `v_breakdown`.
- Migration `0058` adds `ledger.v_checks`. A check without anything to compare says `NOT CHECKED`. Before, a ledger
  without accounts reported that no balance differs. It also compares what is owed on a card, and counts a row with
  the statement that prints it.

### Monthly AI audit proposal

- Documented a [monthly read-only audit and owner-approved corrections](docs/proposals/future-proposals.md#3-monthly-ai-audit),
  including signed email approval and rejection, a pilot with writes disabled, security checks
  and revised monthly AWS cost estimates.
  No audit or correction job has been enabled.

### Assets in the ledger

- The new stage `fill_assets` fills `ledger.asset_entries` for physical gold and silver, mutual funds, PPF, EPF,
  NPS, bonds, the US account, employer shares, broker shares and broker cash. It runs before the rules.
- Each purchase and sale is linked to its payment. A gold bill can have several payments, and one bank debit
  can pay for several fund orders. Links are suggestions until a person confirms them.
- A linked payment takes the category of what it paid for, so the money from a sold fund is a redemption and
  not "Money in".
- Units are compared with the CDSL and NPS statements. What does not agree is reported and never adjusted.
- Migration `0056` lets the job write entries, and allows a change that moves only cost. `0057` counts that cost
  in `v_holdings`.
- The stage does nothing until a person adds rows to `ledger.assets`.

### Ledger job

- `personal_finance/ledger/` fills the ledger from the bank, card and alert rows. It joins alerts
  with their statement rows, pairs card bills and own transfers, applies the approved rules,
  follows cash and fixed deposits, and gives the rest a likely type. It is not deployed yet.
- Each stage saves its work and its progress together, so a failed run continues where it
  stopped. Only one run works at a time.
- Failures are sent to CloudWatch with the name of the stage and a fixed reason.
- Migrations `0052` and `0053` add the log of the job and its own login.
- One unusual record no longer stops every later run. Split withdrawals, splits that do not add up
  and withdrawals that were counted twice are reported as open records.
- A run that missed a statement repeats all its stages, and a full run replaces an unfinished run of
  the open records.
- Added the deployment of the job, for dev only: a stack with its own dependency layer, and
  a workflow that deploys it. Deploy it before the EventBridge stack, which now needs it.
- The job has its own Aurora client, which logs every attempt to reach a paused database. A refused
  database login is now reported as `login_failed`.
- For now the job uses the database login of BookKeeper. Its own login, `ledger_writer`, follows later.
- The discovery schedules file and **Invoke Scheduled Event**, which was Invoke Email Discovery, also
  hold the events of the ledger. Its monthly schedule is off.
- Every part of the job logs what it did, with counts and reasons but no private values.
- Equal payments on one day are now joined with their alerts, first by name. An alert that is left over is
  marked as a suspected duplicate for a person to check, and nothing is removed.
- A second alert for one payment is no longer joined to another equal payment by a later run.
- The job waits up to 5 minutes for a paused database.
- Pull requests now build the ledger package and run the job on a real PostgreSQL 16.
- The job estimates the interest inside returned SBI sweep deposits, and the breakdown counts it as income.
  An amount that a person types always wins. Migrations `0054` and `0055` add this.

### Ledger fixes

- An alert and its statement row that were saved apart can be joined later. One row replaces
  the other, and only one is counted.
- Money that a person has written off is counted as an expense.
- An amount cannot be lower than its confirmed links, and cash and deposit rows must agree with
  the bank row.
- Every change of a rule is recorded, with its limits and priority.

### Ledger tables

- `v_bank_balances` shows the last balance of each bank.
- Migrations `ledger/0038` to `0043` add fixed deposits, accounts, assets, dues and the links that
  join payments to them, with a view of each balance. Fixed deposits for emergencies have
  their own total.
- Migrations `analytics/0044` to `0046` add the first reporting views: card spending, investment
  transactions, holdings, and a breakdown by financial year, month and category. Money that was
  lent is never counted as spending.
- Migrations `ledger/0030` to `0036` add the categories, the category rules, the transactions and the
  history of decisions, with the names of every category. No rows are added to the
  transactions yet.
- `v_transactions` shows whether an alert is matched, waits for its statement or needs
  review. `v_descriptions` lists the descriptions that new rules can come from.
- A transaction that no rule knows can still get a likely type, such as expense, while its
  status stays "not sure".
- `cash_transactions` holds the cash withdrawals from the bank and the cash spending that is
  typed by hand. `v_cash` shows the cash in hand.
- The plan links payments to assets with three simple tables: `assets`, `asset_entries` and
  `links`. They replace the movements and lines of the earlier plan.
- The plan now covers receivables and liabilities.

### Ledger plan

- The plan now decides what each movement is before it gets a category. It starts with
  card payments and transfers, and checks the balances at the end.
- Rules map repeated descriptions to categories. A person approves a rule once, not each
  transaction, and a choice made by a person is never changed.
- Added the full list of expense, income, investment, transfer and refund categories. A
  loan instalment is an outgo: its interest is an expense and its principal a repayment.
- Fixed the fields of the first four tables. An alert and its statement row share one
  transaction, so nothing is counted twice. A monthly Lambda keeps the ledger up to date.

### Monthly quality report

- A plan for a scheduled Lambda that runs the quality checks on the 15th of each month
  and saves a report in S3. It starts after the ledger.

### SBI Card EMI lines

- The SBI Card reader accepts statements with a merchant EMI. The installment and
  conversion lines are not in the printed totals, so they are kept in the
  statement metadata as `emi_notes` and not as transactions.
- One tax line can cover a fee and EMI interest. A refunded fee, its tax and a
  table heading split over two lines are also accepted. Totals must still match.
- Earned reward points can be negative when refunds take points back.

### NPS portal statements

- Added Tier II portal import for a POP to DIRECT scheme switch. Migration
  0029 preserves both legs separately from charges and contributions.
- Added a reader for Tier I year-to-date portal exports and migration 0028.
  Monthly, full-year and overlapping portal statements can coexist without
  repeating movements. Coverage checks now distinguish pension tiers.

### Source checks

- Added a manual current-year quality query and a proposal for checking each load.
  Automated checks and alerts are planned for later deployment.
- A `quality` schema with checks on the source tables: balances that continue between
  statements, missing months, card payments and salary in the bank, and card limits.
- The checks no longer warn about a salary that moves on to another bank, one bank
  payment that covers several cards on the same day, or a card that is only named on
  a line of zero.
- A pull request to `dev` deploys these checks. Files that did not change are skipped, and
  edited ones are applied again. Other migrations still deploy only after a merge.

### Ledger plan

- The ledger proposal has rules for matching, transfers, spending and missing data,
  with proposed tables, checks and an order of work.
- A list of data tests that close the source phase.

### Migration runner safety

- The runner stops at the first migration that fails and lists the files that it
  did not run. Before this, it attempted them.
- A new migration that updates rows, changes a column type or contains
  procedural code must say so in a `-- Reviewed:` comment. Existing migrations
  are unchanged.
- The safety test finds every migration, instead of using a fixed list.

### Formatting

- isort and Black are configured in `pyproject.toml`, pinned to exact versions
  and checked on every pull request. They moved from the project dependencies to
  the `format` group.
- All Python files follow this formatting. Behaviour is unchanged.

### Privacy checks

- A check for private files, credentials, account numbers and personal
  identifiers. It runs on every pull request and as an optional commit hook.
- Git ignores statement, spreadsheet, key and environment files everywhere.
- Failed migrations report the SQLSTATE. The database message is shown only for
  errors about the SQL itself, because others can contain row values.
- The Aurora endpoint, its security group and the tunnel instance ID are no
  longer in the repository. The tunnel workflow reads its fallback instance from
  the `TUNNEL_FALLBACK_INSTANCE_ID` secret.

### Scheduled discovery

- An EventBridge schedule for each label and `has_attachment` value that can
  run, kept in one parameter file. Only two are enabled: every label, on the
  1st of each month at 2 AM India time, once for statements and once for alerts.
- A workflow that sends any of these events by name, even when its schedule is
  disabled.
- The EventBridge stack is limited to `dev` and no longer has a placeholder
  schedule.

### ICICI card font and overdrawn HDFC balances

- The ICICI card reader decodes a fourth font for printed amounts.
- The HDFC Bank reader accepts a negative running balance.

### Loan, holding changes and quiet HDFC months

- Migration 0026 for a loan schedule, with a view that compares each payment
  with its bank row.
- Migration 0027 for opening holdings, splits, bonuses and demergers, with a
  view that lists an event whose cost does not add up.
- The HDFC Bank reader accepts a month without transactions when the printed
  totals and counts are zero.

### SBI Card statements

- The Email Reader unlocks card statements whose buttons repeat a setting. It
  accepts this only for buttons, which hold no statement data.
- A proposal that lists what the ledger needs and no statement gives.

### Vested

- A reader for Vested order, dividend and deposit emails. It refuses an email
  that leaves out an order, and excludes emails received before April 2025.
- Migration 0025 for the movements of the US account, with views for the units
  held and the cash. Older rows, tax and interest are typed by hand.
- Review queries that list possible repeats, dividends without tax and deposits
  without a bank row.

### Bank and card coverage

- Review queries that list the days no bank or card statement covers, for each
  account, without printing account numbers.
- The plan for the next sources drops Wint Wealth.

### Provident funds and share plan

- Migration 0023 for PPF and EPF. EPF months point to their salary slip, and PPF
  deposits point to their bank row.
- Migration 0024 for shares bought through an employer share plan, with the
  amount in the currency of the shares and in rupees.
- Review queries that suggest bank rows and list what is missing.

### Bonds

- Migration 0022 for gold bonds and corporate bonds, and their purchases, sales,
  interest and repayments. Each payment can point to its bank row.
- Review queries that suggest the bank row of a bond payment.

### Physical gold and silver

- Migration 0021 for items that are held and their purchases. Inherited items
  have no cost.

### Salary slips

- A salary slip reader for four layouts. It stores each earning, deduction and
  employer contribution, and refuses a slip whose totals do not agree.
- Migration 0020 for the salary rows, with views by month and by financial year,
  and review queries that find missing months and labels without a category.
- A command that checks slips locally and uploads them under their own names, in
  a folder for each financial year. It uploads nothing unless told to.
- The S3 event, the queue filter and the BookKeeper permission now include the
  salary folder.

### NPS statements

#### Added

- An NPS statement reader for the monthly and annual PDFs of both tiers. It
  stores contributions, units, charges and holdings by scheme, and checks them
  against the printed totals. Personal details are not stored.
- Support for the NPS layout of November 2026, with one table for each scheme.
- Migration 0019 for pension rows. Monthly and annual rows are both stored
  and marked, and a view counts each movement once.
- A selection rule for the NPS label, and review queries that find missing months
  and compare the monthly statements with the annual one.

### Phase 2B investment ingestion

#### Added

- A Zerodha weekly Funds Ledger reader for active and empty weeks. It reads the
  current layout and the 17-column layout used until June 2026, including rows
  and digits that ordinary table extraction loses, and a table heading that
  moved to the next page. Pending obligations stay in statement metadata. Continuity can
  check the first movement against the preceding week's last balance.
- A standalone, local PostgreSQL 16 test for the draft document identity
  migration, covering legacy compatibility, replay, conflicts and rollback.

- Opt-in attachment routing with separate outcomes, a Funds Ledger builder
  and continuity checks for empty and active weeks.
- A Zerodha Contract Note reader. It stores each execution and charge, and
  checks them against the printed averages, totals and net amount. A net
  difference of exactly 0.01, or up to 0.0001, is recorded as
  `ROUNDING_DIFFERENCE`. It also reads the two layouts of 2024, with
  derivatives and brokerage.
- A CDSL CAS reader. It stores holdings, movements, pledges and fund
  transactions by account, and checks every account against the printed
  summary. It covers the layouts used since March 2024.
- Selection rules for the older ledgers, contract notes and CAS files, assigned
  to the Zerodha and CDSL labels. The Coin label is set in the same way.
- Other PDFs under a label with rules are stored in an `unsupported/` folder in
  the label's investments path. BookKeeper acknowledges them without reading.
- Draft migrations 0016 to 0018 for trades, charges and assets.
- A Coin table exporter, versioned reader, and order writer.
  It reads the current allotment and redemption layouts, and the
  seven-column redemption of 2025. Draft migration 0015 follows 0014.
- Read-only investment coverage queries and a PostgreSQL writer job in the test workflow.

#### Changed

- The Aurora tunnel workflow can start the host in one of four sizes, for when
  AWS has no capacity for the usual one.
- The investments proposal now covers four document families, in six slices.
- A [plan](docs/proposals/next-sources.md) for the next sources and the asset register,
  with designs for [NPS statements](docs/proposals/nps.md) and
  [salary records](docs/proposals/salary.md).
- PDF discovery paces its Gmail requests, waits when Gmail limits them and does
  not read registered messages again, so an interrupted scan can be resumed.

#### Fixed

- The funds ledger reader accepts real weeks without movements, which do not
  print the broker's name.
- The Email Reader can unlock a PDF whose signature value cannot be decoded. It
  leaves out that value only. Other unreadable content is still refused.
- The data model wrongly said that a corrected statement with a reused filename
  is always rejected. The Email Reader can rename it first, and it is then saved
  as a second original.

### Phase 2D notification ingestion

#### Added

- BookKeeper reads version 3 email alerts and saves each one once in
  `source.transaction_notifications`, apart from confirmed postings. Exact
  copies are linked to the original. Changed content for a saved alert is
  rejected for review.
- Migrations `0009` to `0012` add `document_type` to `bookkeeper_tracker`, and
  the alert table with its indexes and grants. Existing rows become
  `STATEMENT`. Apply them before deploying this BookKeeper.
- Reason codes `unsupported_notification_path`,
  `unsupported_notification_schema`, `invalid_notification_payload` and
  `notification_conflict`. All are permanent failures.
- `INPUT_BUCKET` and `INPUT_OBJECT_PREFIX` settings for the BookKeeper Lambda.
  Alerts outside that location are rejected.

#### Changed

- BookKeeper sends only `.pdf` files to the statement readers.
- The attachment bucket also announces new `.json` files under the statements
  prefix. Files stored before the rule went live were replayed through the
  ingestion queue.
- `book_keeper.recover` and `book_keeper.reconcile` act on statements only.
  Both now need migration `0009`, except previews of a snapshot taken before
  migration `0008`.
- Migration `0013` limits `v_statement_summary` to statements. It creates the
  view where `0007` was never applied. Do not run `0007` after it.

### Phase 2C notification extraction

#### Added

- Email Reader extracts one validated transaction from bank and card alerts
  for eight labels and stores it as version 3 JSON, filed by local receipt
  month. Regression tests use synthetic messages.
- An `EXCLUDED` outcome for recognized non-transaction messages, such as OTP,
  KYC, reminder and declined-payment notices. It is final and is not retried.
- `processing_type` on new registrations. Older rows keep their previous
  behaviour.

#### Changed

- Notifications prefer HTML over flattened plain text. A generic binary
  part is treated as an inline image only when its disposition, filename
  and content ID agree with an image in the HTML. PDF and legacy mail
  extraction keep their existing behaviour.
- Both SBI account labels support structured and flattened transfers,
  including NEFT, RTGS, IMPS and UPI, plus NACH debits, cheque payments
  and completed standing instructions. Beneficiary delivery confirmations
  remain excluded.
- Email Reader recognizes older HDFC card charges, HDFC account transfers,
  SBI Card bill payments, ICICI online payments and card credits, and dated
  Scapia bill receipts. The configured label still determines the S3 path.
- Recognized login alerts, card statement notices and upcoming payment
  reminders are excluded. Undated financial events still fail validation.
- Additional notification layouts cover SBI automatic sweeps out of
  savings, internet banking receipts, YONO, cash deposits and debit-card
  purchases, HDFC sender details and ICICI account transfers under the
  card child label. The matched instrument determines the JSON fields.
- Exclude identified account holds, settings notices, Scapia billing
  summaries and HDFC beneficiary confirmations. Keep incomplete
  transaction alerts available for review.
- SBI term-deposit notices, cheque-book issuance and email-address changes
  are excluded. Undated tax deductions and clearing credits that give only
  the cheque date report `missing_notification_date` for review.
- Gmail 403 errors distinguish known quota and access failures when the SDK
  supplies a reason. Unknown responses retain the combined reason code.
- **Breaking:** `EMAIL_DISCOVERY` requires a Boolean `has_attachment`, and
  every label needs Boolean `is_pdf` and `is_email_notif` flags.
- Notification discovery leaves out messages with a PDF. A child label wins
  over its parent, and conflicting labels fail instead of using scan order.
- `has_attachment` on a registration now records the observed value.
- Extraction tasks carry an `EMAIL_EXTRACTION` marker. Tasks without it still
  work.
- Notification discovery skips registered messages before reading Gmail, uses
  fewer Gmail requests and waits when Gmail limits them. A long scan that
  stops early continues with the remaining messages when it is run again.
- A failed extraction is retried once after about 45 seconds, then moves to the
  dead-letter queue. It was retried up to four times, 90 minutes apart. At most
  two extractions run at once.
- The Email Reader Lambda template sets `TZ` to Indian time, so receipt months
  and `received_at_local` no longer use UTC.

### Documentation

- Split the proposals into [one document for each phase](docs/proposals/README.md),
  with the status of each.
- Added the [email notifications guide](docs/proposals/email-notifications.md) covering
  label-specific extraction, the version 3 notification JSON contract,
  S3 routing and offline acceptance checks.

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
