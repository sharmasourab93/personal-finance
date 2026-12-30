"""Find the statement row that an alert describes."""

import re
from collections import defaultdict
from collections.abc import Iterable

from ledger.matching.pairs import unique_pairs
from ledger.models import Evidence

DAYS = 3


def match_alerts(
    alerts: Iterable[Evidence], rows: Iterable[Evidence]
) -> dict[str, str]:
    """Return the key of each alert with the key of its statement row.

    The account, direction, amount and currency must be equal. The best
    evidence is the same reference, then the same day, then a close day.
    Different references do not reject a pair, because one bank prints other
    numbers in its alerts than in its statements.
    """
    by_value = defaultdict(list)
    for row in rows:
        by_value[_value(row)].append(row)
    candidates = {}
    for alert in alerts:
        found = []
        for row in by_value[_value(alert)]:
            days = abs((alert.transaction_date - row.transaction_date).days)
            if days > DAYS:
                continue
            reference = _plain(alert.reference)
            if reference and reference == _plain(row.reference):
                rank = 0
            else:
                rank = 2 if days else 1
            found.append((row.key, rank))
        candidates[alert.key] = found
    return {alert: row for alert, (row, _) in unique_pairs(candidates).items()}


def _value(record: Evidence) -> tuple[object, ...]:
    return (
        record.institution_code,
        record.direction,
        record.amount,
        record.currency,
    )


def _plain(reference: str) -> str:
    return re.sub(r"\W", "", reference).lstrip("0").upper()
