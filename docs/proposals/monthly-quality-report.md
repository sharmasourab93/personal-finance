# Monthly quality report

**Planned, after the [Ledger](ledger.md).** On the 15th of each month, a Lambda runs the quality
checks and saves a report in S3. Nothing here is built. See [all proposals](README.md).

Never add amounts, account references or names here.

## Why

The readers reject a statement that does not add up. They cannot notice a statement that never
arrived, or a card payment without a bank row. The [quality checks](../../personal_finance/data-auto-deploy/sql/quality/0001_source_checks.sql)
find those, but only when a person runs them.

## Start when

- Every Ledger check passes, and one month agrees with the maintainer's spreadsheet.
- The current findings are fixed, or explained in `quality.accepted_findings`. Otherwise every
  report repeats the same list.

Until then, run the checks by hand once a month:

```sql
SELECT check_name, source, account, look, look_at
FROM quality.v_source_checks WHERE status = 'LOOK';
```

## How it works

```text
EventBridge Scheduler, 15th at 09:00 India time
  -> Quality Report Lambda
       -> Aurora: read the checks, never write
       -> S3: read last month's findings, save this month's report
```

1. The schedule starts the Lambda with the month to report on, which is the previous month.
2. The Lambda reads the quality views in one read-only transaction. Aurora pauses when it is idle,
   so the first call waits and tries again until the database is awake.
3. It compares the findings with those of the last report.
4. It saves the new report. It never repairs data, loads a statement or accepts a finding.

## The report

The files go in the existing attachment bucket, in a folder of their own:

```text
pfin-sourab/monthly-reports/2027-01/report.html
pfin-sourab/monthly-reports/2027-01/findings.csv
```

`report.html` opens in a browser and has these parts:

| Part | Shows |
|---|---|
| Result | Clean or needs attention, with the number of new, open and solved findings |
| New | Findings that the last report did not have |
| Still open | Older findings, and the month each one first appeared |
| Solved | Findings that are gone or accepted since the last report |
| Statements | Each account, and whether the statement for the month arrived |
| Ledger | Each Ledger check, and any month that is incomplete |
| Not checked | Checks that could not run, such as a card without a stored balance |

Each finding has the check, the account type, the date, the reason, what to do next and an ID to
look up in `quality.v_findings`. **Amounts, descriptions and account numbers stay in Aurora.**

`findings.csv` has the same list for a spreadsheet. The next report compares against it.

A finding needs the same ID every month. Most use a statement or row ID. `newest statement` uses the
account's position in a list, which can change, so it needs a fixed ID first.

## What must be added

| Part | Change |
|---|---|
| Lambda | A small package, `personal_finance/quality_report/`, with its own role, tests and deployment workflow |
| Schedule | One schedule, `cron(0 9 15 * ? *)` in `Asia/Kolkata`, in the existing schedule group. It calls the Lambda directly. |
| Database login | A `quality_reader` role that can only read the `quality` views |
| Grants | In the quality SQL file itself. Each deployment drops and creates the views, which removes older grants. |
| Expected statements | A table of accounts with their start, end and frequency. Today `newest statement` warns only after 65 days. |
| S3 access | The Lambda can read and write only `pfin-sourab/monthly-reports/` |

The Lambda does not need the private network. The Data API and S3 are reached with IAM permissions.

**The folder name matters.** New files under `pfin-sourab/statements/` and `pfin-sourab/salary/` start
BookKeeper. `monthly-reports` matches neither rule. Keep `statements/` out of the path, and add a test
for it.

## Collect statements before the report

`ALL_STATEMENTS` in the [discovery schedules](../../infra/params/email-discovery-schedules.json) runs
only on the 1st. A statement that arrives on the 3rd would wait until the next month, and the report on
the 15th would call it missing. Run the discovery on the 14th as well, with `cron(0 2 1,14 * ? *)`.

This needs the discovery schedules to be deployed, which the [roadmap](../roadmap.md) lists as a
separate step.

## If something goes wrong

- **The job fails:** Scheduler tries again, then puts the event in a dead-letter queue. Until emails
  exist, a missing folder for the month is the sign, so look for the report after the 15th.
- **Only some checks run:** the report says so at the top. It never shows a clean result.
- **It runs twice:** the second run replaces the same files. The bucket keeps the older version for
  30 days.
- **The first report:** there is nothing to compare with, so every finding is new.

## Cost

Expect well under one US dollar a month. The largest part is likely the stored database login. One
short Lambda run, a few small files and about 15 minutes of Aurora add little. Check the prices for the
region before building.

## Order of work

1. Add the expected statements, fixed finding IDs, the `quality_reader` role and its grants.
2. Build the report from invented findings, with tests for new, open, solved and failed checks.
3. Deploy the Lambda without a schedule. Start it by hand and compare it with the query above.
4. Add the discovery run on the 14th, then turn on the schedule.
5. Check the first two reports by hand.

The phase is complete when two reports in a row match a manual check.

## Later: emails

Send an email after the report is saved, with the number of new findings and where to find the report.
Also send one when the job fails. Never put amounts or account numbers in an email. The checks after
every load, in [quality after ingestion](ingestion-quality.md), can follow if a monthly report is too
slow.

## Decisions to make

| Question | Suggestion |
|---|---|
| Keep amounts out of the report? | Yes. The bucket is private, but files get downloaded and shared. |
| How long are reports kept? | No limit. They are small and show when a problem started. |
| Which environment? | `dev`, where the data is |
