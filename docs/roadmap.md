# Roadmap

What has been built, and what comes next. Plans have no dates and can change.

## Built so far

| When | Milestone | Why it mattered |
|---|---|---|
| October 2026 | Readers for eight bank and card formats (#1) | Proved that statements could be read and checked against their own totals |
| October 2026 | Storage, messaging and the BookKeeper Lambda (#2 to #6) | Moved processing from local files to events in AWS |
| December 2026 | Email Reader (#7, #8) | Collected statements from Gmail instead of by hand |
| December 2026 | Queued extraction (#9) | Let one failed email be retried on its own |
| December 2026 | Aurora database and migrations (#10, #11) | Added a relational store with controlled schema changes |
| December 2026 | Statement saving and duplicate detection (#12) | Completed the path from email to database, and made repeats safe |
| December 2026 | Repository restructure and documentation (#13, #14) | Made the project easier to navigate and review |
| December 2026 | Test workflow and stronger tests (#15) | Shows whether a change breaks the tests before it is merged |
| December 2026 | Transaction alerts, from email to database (Phases 2C and 2D) | Shows bank and card activity before the statement arrives |

The [changelog](../CHANGELOG.md) has the details.

## Next

**Run without manual steps**
- Deploy the [discovery schedules](architecture.md#discovery-schedules), which are built.
- Send an alert when a message reaches a dead-letter queue.

**Make changes safer**
- Compare every ICICI card layout with its printed totals, and check card
  transaction dates against the statement period.
- Stop the migration runner after the first failure.
- Send permanent failures to review without five attempts.
- Replace stored AWS keys in GitHub with short-lived credentials.

## Later

1. **Investment statements:** finish checking Zerodha, Coin and CDSL. Vested is live on `dev`. NPS,
   salary slips, bonds, metals, provident funds and the share plan are on `dev`.
2. **Alert matching:** link each saved alert to its confirmed transaction once
   the statement arrives.
3. **Asset register:** give each asset one identity, and record assets that have no
   statement.
4. **Ledger:** link transfers, card payments and refunds so nothing is counted
   twice. It also covers PPF and fixed deposits. The [data model](data-model.md#planned-ledger) explains why.
5. **Monthly quality report:** a [scheduled job](proposals/monthly-quality-report.md) that
   runs the quality checks on the 25th and saves a report in S3. Emails come after that.
6. **Reporting:** summaries built from the ledger, not from raw statements. The goal is
   to replace the maintainer's spreadsheet.

The [proposals](proposals/README.md) cover the first three. The ledger comes before
reporting, because totals from raw statements would be wrong.
