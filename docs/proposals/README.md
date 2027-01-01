# Proposals

One design document for each phase, from email to database.

| Proposal | Phase | Status | Covers |
|---|---|---|---|
| [Investments](investments.md) | 2B | Live on `dev` | Zerodha, Coin and CDSL documents |
| [Email notifications](email-notifications.md) | 2C | Live on `dev` | Turning alert emails into JSON files in S3 |
| [Notification ingestion](notification-ingestion.md) | 2D | Live on `dev` | Saving those files to Aurora as provisional alerts |
| [Notification matching](notification-matching.md) | 2E | Live on `dev`, as part of the ledger | The first idea for linking alerts to statements. The ledger plan replaces it. |
| [NPS statements](nps.md) | Sources | Live on `dev` | Monthly and annual NPS statement PDFs |
| [Salary records](salary.md) | Sources | Live on `dev` | Salary slips uploaded by hand: earnings, deductions and net pay |
| [Next sources and the asset register](next-sources.md) | Sources | Mostly built | Where each record comes from, and what still has no source |
| [Quality after ingestion](ingestion-quality.md) | After Ledger | Proposed | Checks after every load. The monthly quality report comes first. |
| [Ledger](ledger.md) | Current | Live on `dev`, monthly schedule not on yet | Its rules, tables, checks and stages, and what no statement gives |
| [Investment gains](investment-gains.md) | After Ledger | Partly built | Cost, gains and fees of each sale, their evidence, and the year-end close |
| [Monthly quality report](monthly-quality-report.md) | After Ledger | Planned | A scheduled Lambda that saves the check results in S3 on the 15th |
| [Future proposals](future-proposals.md) | After Ledger | Proposed | One page for analytics with a Money page and questions in plain words, taxation, and a monthly AI audit |

Update the status here and at the top of the proposal when a phase changes.
The [roadmap](../roadmap.md) shows how the phases fit the wider plan. Reports of finished work are in
[history](../history/README.md).
