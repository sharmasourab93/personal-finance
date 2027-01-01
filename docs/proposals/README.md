# Proposals

One design document for each phase, from email to database.

| Proposal | Phase | Status | Covers |
|---|---|---|---|
| [Investments](investments.md) | 2B | Deployed to dev, history loading | Zerodha, Coin and CDSL documents |
| [Email notifications](email-notifications.md) | 2C | Live on dev | Turning alert emails into JSON files in S3 |
| [Notification ingestion](notification-ingestion.md) | 2D | Live on dev | Saving those files to Aurora as provisional alerts |
| [Notification matching](notification-matching.md) | 2E | Planned | Linking each alert to its confirmed transaction |
| [NPS statements](nps.md) | Current | Live on `dev` | Monthly and annual NPS statement PDFs |
| [Salary records](salary.md) | Current | Live on `dev` | Salary slips uploaded by hand: earnings, deductions and net pay |
| [Next sources and the asset register](next-sources.md) | Next | Partly built | Checks before the ledger, and the asset register |
| [Quality after ingestion](ingestion-quality.md) | Before Ledger | Proposed | Current-year checks, review and alerts |
| [Ledger](ledger.md) | Current | Tables written | Its rules, tables, checks and order of work, and what no statement gives |
| [Investment gains](investment-gains.md) | After Ledger | Partly built | Cost, gains and fees of each sale, their evidence, and the year-end close |
| [Tax comparison](tax-comparison.md) | After gains | Proposed | Our gains, the broker reports and the AIS side by side, for a tax adviser |
| [Monthly quality report](monthly-quality-report.md) | After Ledger | Planned | A scheduled Lambda that saves the check results in S3 on the 15th |
| [Future proposals](future-proposals.md) | After Ledger | Proposed | One page for analytics with a Money page and questions in plain words, taxation, and a monthly AI audit |

Update the status here and at the top of the proposal when a phase changes.
The [roadmap](../roadmap.md) shows how the phases fit the wider plan.
