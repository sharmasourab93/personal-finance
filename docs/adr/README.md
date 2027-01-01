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
| [0006](0006-ledger-job.md) | Build the ledger as a job with stages | 2026-12-31 |
| [0007](0007-evidence-and-meaning-apart.md) | Keep evidence and meaning apart | 2026-12-30 |
| [0008](0008-gains-by-hand.md) | Calculate gains with a command that a person starts | 2027-01-01 |

Dates are when the change was merged. All records were written afterwards: 0001 to
0005 in December 2026, with reasons from the maintainer, and 0006 to 0008 in
January 2027, with reasons from the [ledger](../proposals/ledger.md) and
[gains](../proposals/investment-gains.md) designs. The alternatives were reviewed
when writing, unless a record says otherwise.

## Adding a record

Add one when a choice is hard to reverse or has real alternatives. Copy the
[template](template.md) and use the next number. If a decision changes, write a
new record and mark the old one as superseded.
