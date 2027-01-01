"""Load the official prices of every fund in the ledger into Aurora.

From the folder personal_finance, with AWS credentials and AURORA_CONNECTION:
    python -m ledger.load_prices          # try everything, and save nothing
    python -m ledger.load_prices --save

It downloads only what is missing, so it can be started again at any time.
"""

import argparse
from collections.abc import Sequence
from datetime import date

from ledger.errors import LedgerError
from ledger.prices.amfi import PriceError, fetch
from ledger.storage.aurora import AuroraClient
from ledger.storage.database import Database
from ledger.storage.prices import PriceStore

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
    store = PriceStore(database)
    try:
        periods = store.needed(date.today())
        for period in periods:
            print(f"{period.isin}  {period.start} to {period.end}")
        # Nothing is saved before every file is complete.
        prices = fetch(periods)
        with database.transaction() if save else database.rehearsal():
            added = store.save(prices)
    except LedgerError as error:
        fund = error.isin if isinstance(error, PriceError) else None
        print(f"Nothing was saved: {error}{f' ({fund})' if fund else ''}")
        return 1
    print(
        f"{len(periods)} funds, {len(prices)} prices read, {added} new ones"
        f" {'saved' if save else 'found. Nothing was saved'}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
