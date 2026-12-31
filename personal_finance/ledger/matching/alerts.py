"""Find the statement row that an alert describes."""

import logging
import re
from collections import Counter, defaultdict
from collections.abc import Iterable

from ledger.logs import log_event
from ledger.matching.pairs import unique_pairs
from ledger.models import Evidence

logger = logging.getLogger(__name__)

DAYS = 3
_EVIDENCE = ("same_reference", "same_day", "close_day")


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
    pairs = unique_pairs(candidates)
    log_event(
        logger,
        "alerts_compared",
        alerts=len(candidates),
        paired=len(pairs),
        evidence=Counter(_EVIDENCE[rank] for _, rank in pairs.values()),
        without_candidate=sum(not found for found in candidates.values()),
        more_than_one_candidate=sum(
            bool(found) and alert not in pairs
            for alert, found in candidates.items()
        ),
    )
    return {alert: row for alert, (row, _) in pairs.items()}


def _value(record: Evidence) -> tuple[object, ...]:
    return (
        record.institution_code,
        record.direction,
        record.amount,
        record.currency,
    )


def _plain(reference: str) -> str:
    return re.sub(r"\W", "", reference).lstrip("0").upper()
