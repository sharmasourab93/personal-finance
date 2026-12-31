"""Stage 1: add new statement rows, alerts and typed cash."""

import logging

from ledger.logs import log_event
from ledger.matching.alerts import DAYS, match_alerts
from ledger.models import Evidence, OpenRecord, RunContext, StageResult
from ledger.storage.evidence import EvidenceStore
from ledger.storage.transactions import TransactionStore

logger = logging.getLogger(__name__)

_ROW = "source_tracker"
_ALERT = "transaction_notifications"
_DIRECTIONS = ("credit", "debit")


class AddRows:
    """Add each transaction once, together with its alert when it has one."""

    name = "add_rows"
    output_table = "transactions"

    def __init__(
        self, evidence: EvidenceStore, transactions: TransactionStore
    ) -> None:
        self._evidence = evidence
        self._transactions = transactions

    def run(self, context: RunContext) -> StageResult:
        alerts = {
            item.key: item
            for item in self._evidence.alerts_to_join(context.cutoff)
        }
        rows = {
            item.key: item
            for item in self._evidence.rows_to_join(context.cutoff)
        }
        # Match with everything, so that a small run cannot hide a second
        # candidate.
        pairs = [
            (alerts[alert], rows[row])
            for alert, row in match_alerts(
                alerts.values(), rows.values()
            ).items()
            if context.includes((_ALERT, alert))
            or context.includes((_ROW, row))
        ]
        joined, confirmed, late, separate, unclear = [], [], [], [], []
        for alert, row in pairs:
            if alert.transaction_id is None and row.transaction_id is None:
                joined.append((alert, row))
            elif row.transaction_id is None:
                confirmed.append((alert, row))
            elif alert.transaction_id is None:
                late.append((alert, row))
            elif alert.is_counted and row.is_counted:
                # Nothing is deleted, so a person removes one of the two.
                unclear.append(
                    OpenRecord((_ALERT, alert.key), "counted_twice")
                )
            elif not alert.is_used:
                separate.append((alert, row))
            else:
                # Both rows are in the ledger, and a person has used the one
                # that would go.
                unclear.append(OpenRecord((_ALERT, alert.key), "both_used"))

        paired = {item.key for pair in pairs for item in pair}
        new_rows = _new(rows, _ROW, paired, context)
        unclear += [
            OpenRecord((_ROW, row.key), "direction_unknown")
            for row in new_rows
            if row.direction not in _DIRECTIONS
        ]
        new_rows = [row for row in new_rows if row.direction in _DIRECTIONS]
        new_alerts = _new(alerts, _ALERT, paired, context)
        cash = self._transactions.add_cash(context.cutoff)
        added = cash + self._transactions.add(new_rows, new_alerts, joined)
        self._transactions.confirm_alerts(confirmed)
        self._transactions.replace(separate)
        self._transactions.add_alerts(late + separate)
        # Nothing is removed. A person decides, and can set the mark to ignored.
        known = {record.source for record in unclear}
        suspected = [
            OpenRecord((_ALERT, key), "suspected_duplicate", "waiting")
            for key in self._transactions.suspected_duplicates(DAYS)
            if (_ALERT, key) not in known
        ]
        log_event(
            logger,
            "rows_added",
            typed_cash=cash,
            statement_rows=len(new_rows),
            alerts=len(new_alerts),
            rows_with_alert=len(joined),
            alerts_confirmed=len(confirmed),
            late_alerts=len(late),
            separate_rows_joined=len(separate),
            unclear=len(unclear),
            suspected_duplicates=len(suspected),
        )
        return StageResult(
            records_read=len(alerts) + len(rows),
            added=added,
            changed=len(confirmed) + len(late) + len(separate),
            open_records=(*unclear, *suspected),
        )


def _new(
    records: dict[str, Evidence],
    table: str,
    paired: set[str],
    context: RunContext,
) -> list[Evidence]:
    return [
        record
        for key, record in records.items()
        if record.transaction_id is None
        and key not in paired
        and context.includes((table, key))
    ]
