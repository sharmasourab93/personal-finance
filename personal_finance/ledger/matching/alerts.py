"""Find the statement row that an alert describes."""

import logging
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from itertools import product

from ledger.logs import log_event
from ledger.matching.pairs import unique_pairs
from ledger.models import Evidence, are_two_accounts

logger = logging.getLogger(__name__)

DAYS = 3
# Shorter names are too common to prove anything.
LETTERS = 4
_EVIDENCE = ("same_reference", "same_name", "same_day", "close_day")


def match_alerts(
    alerts: Iterable[Evidence], rows: Iterable[Evidence]
) -> dict[str, str]:
    """Return the key of each alert with the key of its statement row.

    The bank, direction, amount and currency must be equal, and the account
    too when both records name one. The best evidence is the same reference,
    then the same day and name, then the same day, then a close day. Different
    references do not reject a pair, because one bank prints other numbers in
    its alerts than in its statements.

    Equal payments on one day can stay in doubt. Each alert then takes any row
    of that day. The rows are all kept, so the totals are right either way.
    """
    by_value = defaultdict(list)
    for row in rows:
        by_value[_value(row)].append(row)
    alerts = list(alerts)
    first_alerts = _without_repeats(alerts)
    candidates = {
        alert.key: [
            (row.key, rank)
            for row in by_value[_value(alert)]
            if (rank := _rank(alert, row)) is not None
        ]
        for alert in first_alerts
    }
    clear = unique_pairs(candidates)
    pairs = {alert: row for alert, (row, _) in clear.items()}
    equal = _pair_equal_payments(first_alerts, by_value, pairs)
    log_event(
        logger,
        "alerts_compared",
        alerts=len(alerts),
        repeated=len(alerts) - len(first_alerts),
        paired=len(pairs) + len(equal),
        evidence=Counter(_EVIDENCE[rank] for _, rank in clear.values()),
        equal_payments=len(equal),
        without_candidate=sum(not found for found in candidates.values()),
    )
    return pairs | equal


def _without_repeats(alerts: list[Evidence]) -> list[Evidence]:
    """Keep one alert when a bank sends several for the same payment.

    Alerts of two accounts are two payments. None is kept when an earlier run
    has already joined one of them.
    """
    payments = defaultdict(list)
    # An alert that the ledger already has comes first.
    for alert in sorted(
        alerts, key=lambda item: (item.transaction_id is None, item.key)
    ):
        if alert.is_repeat:
            continue
        reference = _plain(alert.reference)
        payment = (*_value(alert), alert.transaction_date, reference)
        payments[payment if reference else alert.key].append(alert)

    first = []
    for same in payments.values():
        if len({alert.account_id for alert in same} - {None}) > 1:
            # An alert without an account must not hide one of them.
            same.sort(key=lambda item: item.account_id is None)
        kept: list[Evidence] = []
        for alert in same:
            if all(are_two_accounts(alert, other) for other in kept):
                kept.append(alert)
        first += kept
    return first


def _rank(alert: Evidence, row: Evidence) -> int | None:
    days = abs((alert.transaction_date - row.transaction_date).days)
    if days > DAYS or are_two_accounts(alert, row):
        return None
    reference = _plain(alert.reference)
    if reference and reference == _plain(row.reference):
        return 0
    if days:
        return 3
    # A card alert shows only the first letters of a name.
    name = _letters(alert.description)
    return (
        1 if len(name) >= LETTERS and name in _letters(row.description) else 2
    )


def _pair_equal_payments(
    alerts: Iterable[Evidence],
    by_value: Mapping[tuple[object, ...], list[Evidence]],
    pairs: Mapping[str, str],
) -> dict[str, str]:
    taken = set(pairs.values())
    free = defaultdict(list)
    for value, rows in by_value.items():
        for row in sorted(rows, key=lambda item: item.key):
            if row.key not in taken:
                free[value, row.transaction_date].append(row)
    found = {}
    # Without this order, an alert could take the row that belongs to another
    # one: first by how many of the two accounts are unknown, then by the name.
    for unknown, wanted in product((0, 1, 2), (1, 2)):
        for alert in alerts:
            if alert.key in pairs or alert.key in found:
                continue
            rows = free[_value(alert), alert.transaction_date]
            for row in rows:
                rank = _rank(alert, row)
                accounts = (alert.account_id, row.account_id)
                if (
                    rank is not None
                    and rank <= wanted
                    and accounts.count(None) == unknown
                ):
                    found[alert.key] = row.key
                    rows.remove(row)
                    break
    return found


def _value(record: Evidence) -> tuple[object, ...]:
    return (
        record.institution_code,
        record.direction,
        record.amount,
        record.currency,
    )


def _plain(reference: str) -> str:
    return re.sub(r"\W", "", reference).lstrip("0").upper()


def _letters(text: str) -> str:
    return re.sub(r"[^A-Z]", "", text.upper())
