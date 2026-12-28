# Proposals

One design document for each phase, from email to database.

| Proposal | Phase | Status | Covers |
|---|---|---|---|
| [Investments](investments.md) | 2B | Implemented locally, routes disabled | Zerodha, Coin and CDSL documents |
| [Email notifications](email-notifications.md) | 2C | Live on dev | Turning alert emails into JSON files in S3 |
| [Notification ingestion](notification-ingestion.md) | 2D | Live on dev | Saving those files to Aurora as provisional alerts |
| [Notification matching](notification-matching.md) | 2E | Planned | Linking each alert to its confirmed transaction |

Update the status here and at the top of the proposal when a phase changes.
The [roadmap](../roadmap.md) shows how the phases fit the wider plan.
