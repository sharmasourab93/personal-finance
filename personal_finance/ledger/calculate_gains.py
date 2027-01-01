"""Calculate the cost and gain of every sale, and save it in the ledger.

From the folder personal_finance, with AWS credentials and AURORA_CONNECTION:
    python -m ledger.calculate_gains          # try it, and save nothing
    python -m ledger.calculate_gains --save

A person starts it after a ledger run. It saves a new calculation only when the
result is different, so it can be started again at any time. The totals on the
screen are private.
"""

import argparse
from collections import Counter, defaultdict
from collections.abc import Sequence
from decimal import Decimal

from ledger.errors import LedgerError
from ledger.gains.calculate import Calculation, calculate, financial_year
from ledger.gains.facts import Event
from ledger.gains.lots import Lot
from ledger.storage.aurora import AuroraClient
from ledger.storage.database import Database
from ledger.storage.gains import GainStore

_SECONDS_TO_WAKE_UP = 60


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--save", action="store_true", help="without it, nothing is saved"
    )
    save = parser.parse_args(arguments).save
    client = AuroraClient()
    client.wait_until_ready(timeout_seconds=_SECONDS_TO_WAKE_UP)
    database = Database(client)
    store = GainStore(database)
    try:
        run_id = store.last_run()
        calculation = calculate(store.sources())
        with database.transaction() if save else database.rehearsal():
            saved = store.save(calculation, run_id)
    except LedgerError as error:
        print(f"Nothing was saved: {error}")
        return 1
    print("\n".join(describe(calculation)))
    if saved is None:
        print("The result is the same as the last one. Nothing was saved.")
    elif save:
        print(f"Saved as calculation {saved}.")
    else:
        print("This was a trial. Nothing was saved.")
    return 0


def describe(calculation: Calculation) -> list[str]:
    """The sales of each year and kind, and then what is not proven."""
    parts: dict[int, list[Lot]] = defaultdict(list)
    for lot in calculation.lots:
        if lot.sold_entry_id is not None:
            parts[lot.sold_entry_id].append(lot)
    facts = {fact.entry_id: fact for fact in calculation.facts}
    sales: dict[tuple[str, str], list[Event]] = defaultdict(list)
    for event in calculation.events:
        if event.units < 0:
            year = financial_year(facts[event.entry_id].trade_date)
            sales[year, _kind(event.name)].append(event)
    lines = []
    for (year, kind), events in sorted(sales.items()):
        # A sale without its full cost has no gain.
        lots = [parts[event.entry_id] for event in events]
        known = [lot for group in lots if _is_known(group) for lot in group]
        cost = sum((lot.cost for lot in known), Decimal(0))
        received = sum((lot.received for lot in known), Decimal(0))
        unknown = sum(not _is_known(group) for group in lots)
        lines.append(
            f"{year}  {kind:<15} {len(events):>3} sales  cost {cost:.3f}"
            f"  received {received:.3f}  gain {received - cost:.3f}"
            f"  without a gain: {unknown}"
        )
    reasons = Counter(fact.reason_code for fact in calculation.facts)
    lines += [
        f"{count} purchases and sales: {code}"
        for code, count in sorted(reasons.items(), key=str)
        if code
    ]
    return lines + [
        f"{name}: {code}" for name, code in sorted(calculation.findings)
    ]


def _is_known(lots: list[Lot]) -> bool:
    return bool(lots) and all(
        lot.cost is not None and lot.received is not None for lot in lots
    )


def _kind(name: str) -> str:
    """Dollars and rupees are never added together."""
    if name.startswith("us:"):
        return "US, in dollars"
    if name.startswith("bond:"):
        return "Bonds"
    return "Funds" if name.startswith("INF") else "Shares"


if __name__ == "__main__":
    raise SystemExit(main())
