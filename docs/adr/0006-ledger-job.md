# 0006: Build the ledger as a job with stages

**Status:** Accepted\
**Date:** 2026-12-31 (#36)

## Context

The ledger decides what each transaction means. To do that, it compares records that arrive at different times: a card bill
with a bank payment, a payslip with a credit, an alert with a statement that comes weeks later. A run can also stop halfway,
because the database is waking up or Lambda reaches its time limit.

## Decision

Use one Lambda job that reads everything new and works through ten stages in a fixed order. EventBridge
starts it on the 15th of each month. That schedule is turned on after two months are checked, and until then a person
starts the job.

- Each stage saves its rows and its `done` mark in one transaction. A run that stopped continues at the next stage.
- The table `ledger.runs` is the log, the lock and the resume point.
- The job has its own package, role and Aurora client, and shares no code with BookKeeper.

## Alternatives

| Option | Why not |
|---|---|
| Sort each transaction when BookKeeper saves it | The other half of a match is often not there yet, and a mistake in a rule could stop a statement from being saved |
| SQL views only | No place for a person's decision, and a changed rule would silently change the past |
| A workflow service, such as Step Functions | Each stage would need its own event and permissions, for a job that takes minutes once a month |

## Consequences

- **Good:** a stage can be tried again without adding anything twice, and a check run shows the result without saving it.
- **Good:** a mistake in the ledger cannot stop statements from being saved.
- **Cost:** the ledger is only as fresh as its last run.
- **Cost:** the Aurora client exists twice, so a fix in one must be checked in the other.

## Revisit when

A run comes close to its 15 minutes, or the ledger must be up to date every day.

## Evidence

- [Runner](../../personal_finance/ledger/runner.py), [stages](../../personal_finance/ledger/stages) and
  [tests](../../tests/ledger)
- [Lambda template](../../infra/cfn/ledger-lambda.yml)
- [Ledger plan](../proposals/ledger.md#6-resuming-after-a-crash)
