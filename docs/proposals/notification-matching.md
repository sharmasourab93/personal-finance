# Notification matching

**Phase 2E. Status: live on `dev`, as a part of the [ledger](ledger.md#alerts-and-statements).** See
[all proposals](README.md). **This page is the first idea and is kept as a record.** The ledger plan
replaces it: the link is stored in `ledger.transactions`, and `source` does not change.
Alerts are stored by [notification ingestion](notification-ingestion.md).

**Deferred beyond Phase 2D.** Use a separate matching operation when
either an alert or a statement arrives. The existing
[reconcile.py](../../personal_finance/book_keeper/reconcile.py) concerns
statement processing. It does not implement alert matching. Define the
trigger, update permissions and review workflow before building Phase 2E.

| Priority | Evidence | Decision |
|---|---|---|
| P0 | Institution, account, UTR or RRN, amount, currency and direction | Match one consistent candidate only |
| P1 | Card identity, authorization reference, currency, amount and consistent direction | Match only if unambiguous |
| P2 | Account, direction, currency, amount, merchant and time window | Require issuer-specific validation before automation |
| P3 | Similar text or a nearby date alone | Human review |
| P4 | Multiple candidates or conflicting references | Leave unresolved and require review |

Record `MATCHED`, the posting FK, method and verification time atomically.
Preserve the original notification and posting. Keep unmatched alerts
`PROVISIONAL` and mark ambiguous cases `REVIEW`. Never infer confirmation
from age, an email timestamp or an amount alone. Recover missing evidence
through review rather than guessing a value.

Confirmed totals read only confirmed postings. Pending totals, if introduced,
include only eligible unmatched provisional alerts. Once linked, an alert
contributes nothing to pending totals. For example, a ₹2,499 purchase alert
followed by its ₹2,499 statement entry contributes ₹2,499 once.

Test both arrival orders, repeated same-value purchases, duplicate alerts,
late settlements, authorizations, reversals, refunds, foreign exchange
differences, missing counterparts and alerts received after the statement.
Agree on issuer-specific time windows and stale-alert policy before enabling
automatic matching.

## Pilot, validate and backfill

Rehearse with a bounded issuer and date range. Verify replay creates no extra
postings, ambiguous matches stay unresolved, a matched alert stops contributing
to pending totals, and existing statement rows retain their checksums.
Compare confirmed counts and totals by account and currency before and after.
Review exceptions and the backup and rollback plan before expanding coverage.

## Open decisions

1. Which issuer should pilot first?
2. Which issuer-specific matching windows and confidence requirements are
   safe to automate, and how should stale alerts be reviewed?

Before choosing, compare sample alerts with confirmed Aurora postings in
read-only mode. Count exact, uniquely inferred, ambiguous and unmatched cases
per issuer. Manually review a sample of proposed matches and record false
positives. Include messages with multiple labels, failed payments, reversals
and refunds.
