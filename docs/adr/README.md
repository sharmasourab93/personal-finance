# Architecture decisions

Each record explains one significant choice: why it was made, what it cost and
what would change it.

| Record | Decision | Date |
|---|---|---|
| [0001](0001-separate-lambdas.md) | Use separate Lambdas for email and statements | 2026-12-08 |
| [0002](0002-queued-extraction.md) | Queue each email for extraction | 2026-12-12 |
| [0003](0003-aurora-serverless.md) | Use Aurora Serverless v2 that pauses when idle | 2026-12-13 |
| [0004](0004-custom-migration-runner.md) | Use a custom migration runner | 2026-12-13 |
| [0005](0005-statement-identity.md) | Identify statements in several ways, and reject conflicts | 2026-12-24 |

Dates are when the change was merged. Records 0001 to 0005 were written
afterwards, in December 2026. The reasons come from the maintainer. The
alternatives were reviewed when writing, unless a record says otherwise.

## Adding a record

Add one when a choice is hard to reverse or has real alternatives. Copy the
[template](template.md) and use the next number. If a decision changes, write a
new record and mark the old one as superseded.
