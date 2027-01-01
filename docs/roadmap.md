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
| December 2026 | Transaction alerts, from email to database (#16 to #18) | Shows bank and card activity before the statement arrives |
| December 2026 | Investment, pension, salary and US records (#19 to #24) | Added what is owned, next to what is spent |
| December 2026 | Scheduled scans, source checks, and safer changes (#25 to #32) | Collects documents every month, and shows what is missing |
| December 2026 | Ledger: tables, job, assets, salary, loan and refunds (#34 to #44) | Says what each payment means, and counts it once |
| January 2027 | Alarms and a dashboard for failures (#45, #46) | Shows what failed, and why |
| January 2027 | Cost and gain of each sale (#50 to #55) | The base for the yearly figures |

The [changelog](../CHANGELOG.md) has the details.

## Next

**Finish what is running**
- Check two months of the ledger, then turn on its [schedule](architecture.md#91-discovery-schedules).
- Add the SQL checks and evidence views of the [gains](proposals/investment-gains.md#plan-point-by-point), then close
  FY2025-26.

**Make changes safer**
- Send an email when an alarm turns red, through an [SNS topic for alarms](architecture.md#111-messages-through-sns). Today a
  person must look at the [dashboard](monitoring.md).
- Let BookKeeper and the ledger use logins with fewer rights. Both logins exist.
- Compare the two remaining ICICI card layouts with their printed totals, and check the closing balance.
- Check the transaction dates of HDFC and ICICI cards against the statement period.
- Send permanent failures to review without three attempts.
- Replace stored AWS keys in GitHub with short-lived credentials.

## Later

The [monthly quality report](proposals/monthly-quality-report.md) is designed but not built. Analytics with a dashboard,
yearly figures for taxes and a monthly AI audit are on the page of [future proposals](proposals/future-proposals.md).
