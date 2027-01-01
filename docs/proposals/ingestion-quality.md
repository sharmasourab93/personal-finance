# Quality checks after ingestion

**Proposed for later deployment.** The [current-year review](../../personal_finance/data-auto-deploy/review/current_year_quality.sql)
runs manually against Aurora. It reads the existing quality views and source
tables. No worker, alert or repair is enabled by this proposal. The first automated
step is the [monthly quality report](monthly-quality-report.md), which is not built yet.

## Decision to support

Can we trace each current-year movement to evidence and count it once?
Use 1 April in Indian time. A prior-year exception belongs in the backlog
unless it changes an opening balance, holding or current-year match. Keep
the last statement before April for comparison. A cycle crossing April is
checked in full. Count transactions by their own dates.

## When to check

1. After BookKeeper commits a document, signal a separate quality worker.
   A message can contain several documents and fail after one commits.
   Check successful commits even in that case. Also signal terminal failures
   and manual loads. Keep payloads free of financial data.
2. Coalesce signals by environment. Read committed data from Aurora in a
   consistent snapshot. Recheck the affected period, both neighbouring
   statements and potential counterparties. Start with the whole current
   year while volumes are small. Run a daily catch-up for lost signals,
   expired leases, late documents and periods where nothing arrived.
3. Give the worker read access to source data and write access only to its
   own proposed review state. A failed check must never replay ingestion.
   A timed-out write requires a state check before any further action.
   Record failed or stale runs separately so a silent worker cannot pass.

## What to measure

Maintain an expected source inventory in Aurora with account history,
start and end dates, frequency and delivery deadline. Compare due periods
with completed periods, including sources with zero rows. Separately
reconcile discovered, stored and tracked documents. Aurora alone cannot
detect every file missing before registration.

| Area | Evidence and verification |
|---|---|
| Intake | Count revisions by outcome, duplicates with postings, expired leases, conflicts and files without a final tracker state. |
| Bank and card | Recalculate running and closing balances. Compare adjacent periods and openings. Distinguish printed periods from inferred dates. Check card limits only where available. |
| Expenses and transfers | Pair a card payment with a bank debit. Check own-account transfers before classifying spending or salary. Require one unused counterpart and preserve refunds and fees. |
| Income | Compare earnings less deductions to net pay, year-to-date figures and one bank credit. Compare EPF and share deductions to their linked records. |
| Investments | Reconcile broker weeks, trades, fees and cash. Compare CDSL and NPS units across periods. Count movements repeated in annual and monthly documents once. Use the pension movement view. |
| Other assets and debt | Check bond settlements including tax and shared payments, PPF deposits, US funding with FX evidence, dividends, metals, share units and the loan schedule. Explain every difference separately. |

Use the [broker continuity query](../../personal_finance/data-auto-deploy/review/funds_continuity.sql)
and other specialist reviews alongside the current-year summary. Link
presence alone cannot establish economic equivalence. Confirmed statements
provide postings. [Alerts](notification-matching.md) remain provisional.

For each check, store eligible, passed, failed, waiting, unchecked and
accepted counts separately. Report coverage as evaluated items divided by
eligible items, and pass rate as passes divided by evaluated items. Show
zero denominators as unavailable. Track missing periods, unresolved age,
time since the last successful run and time from discovery to resolution.
Do not add exceptions across checks or treat accepted items as passes.
The manual SQL is an initial snapshot. It uses the latest closed month
as a delivery grace period for trailing gaps when earlier data exists.
Replace that approximation with the inventory deadlines before alerting.

## Action and closure

- Alert immediately on new balance breaks, conflicting revisions, duplicate
  postings, missing overdue sources, reused counterparts or failed runs.
  Keep a missing counterpart waiting until its delivery deadline. Alert
  once on expiry and again only on escalation or reopening.
- Keep one private finding per rule, source identity and period in Aurora.
  Use stable document and row keys. Never key on a transaction hash or
  the account ordinal in a display view. A changed evidence version
  reopens the decision. Store review history and the rule version.
- Report only reason codes, period and counts outside Aurora. Keep private
  review details and acceptance reasons in the database. Preserve the
  existing accepted findings. A conflict always requires a person.
- Recover missing documents through ingestion. A manual correction needs
  independent evidence or owner confirmation, a guarded transaction and
  a fresh read after commit. Never manufacture rows from differences,
  promote an alert into a statement or silently change a source amount.
- Permit Ledger work for a period once its opening state, coverage,
  reconciliation and ownership are evidenced or explicitly reviewed.
  Keep unresolved affected totals out of reporting.

## Before deployment

Test duplicate and out-of-order delivery, a partial batch, delayed and
missing statements, an April rollover, replaced cards, reused bank rows,
annual overlap, ambiguous salary credits, a late correction and a failed
worker. Verify a repeated run produces no duplicate alerts. Run in
observation mode and compare a closed month with independently reviewed
evidence before enabling notifications. Agree on deadlines, alert
destination, database permissions and migration design before rollout.
