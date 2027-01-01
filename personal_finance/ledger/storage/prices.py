"""Find which fund prices are needed, and write source.fund_prices."""

from collections.abc import Collection
from datetime import date
from itertools import batched

from ledger.assets.entries import day
from ledger.errors import LedgerError
from ledger.prices.amfi import LONGEST_GAP, Period, Price
from ledger.storage.database import ROWS_PER_WRITE, Database, to_json

_ITEMS = """FROM jsonb_to_recordset(CAST(:items AS jsonb))
                AS r(isin text, price_date date, price numeric,
                     scheme_code integer)"""


class PriceStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def needed(self, today: date) -> list[Period]:
        """From the first trade until the last one, or until today if held."""
        periods = []
        for row in self._db.rows("""
            WITH trades AS (
                SELECT isin, transaction_date AS traded_on,
                       CASE kind WHEN 'sell' THEN -units ELSE units END
                           AS typed, 0 AS entered
                FROM source.investment_transactions
                UNION ALL
                SELECT i.isin, e.entry_date, 0, e.units
                FROM ledger.asset_entries AS e
                JOIN ledger.assets AS a USING (asset_id)
                CROSS JOIN unnest(a.identifiers) AS i(isin)
            ), funds AS (
                SELECT isin, min(traded_on) AS first_day,
                       max(traded_on) AS last_day,
                       sum(typed) > 0 OR sum(entered) > 0 AS is_held
                FROM trades
                WHERE isin ~ '^INF[A-Z0-9]{8}[0-9]$'
                GROUP BY isin
            )
            SELECT f.isin, f.first_day, f.last_day, f.is_held,
                   min(p.price_date) AS oldest, max(p.price_date) AS newest
            FROM funds AS f LEFT JOIN source.fund_prices AS p USING (isin)
            GROUP BY f.isin, f.first_day, f.last_day, f.is_held
            ORDER BY f.isin"""):
            first = day(row["first_day"])
            last = today if row["is_held"] else day(row["last_day"])
            start = first
            if row["oldest"] is not None and day(row["oldest"]) <= first:
                # The last days are read again, to see that they are equal.
                start = day(row["newest"])
                if start >= last:
                    continue
            periods.append(
                Period(
                    row["isin"],
                    start - LONGEST_GAP,
                    min(last + LONGEST_GAP, today),
                )
            )
        return periods

    def save(self, prices: Collection[Price]) -> int:
        """Add new prices. Fail when a stored one is different."""
        items = [
            {
                "isin": price.isin,
                "price_date": price.price_date,
                "price": price.price,
                "scheme_code": price.scheme_code,
            }
            for price in prices
        ]
        with self._db.transaction():
            added = self._db.change_many(
                f"""INSERT INTO source.fund_prices
                        (isin, price_date, price, scheme_code)
                    SELECT isin, price_date, price, scheme_code {_ITEMS}
                    ON CONFLICT (isin, price_date) DO NOTHING""",
                items,
            )
            for batch in batched(items, ROWS_PER_WRITE):
                if self._db.rows(
                    f"""SELECT p.isin {_ITEMS}
                        JOIN source.fund_prices AS p USING (isin, price_date)
                        WHERE p.price <> r.price LIMIT 1""",
                    items=to_json(batch),
                ):
                    raise LedgerError("stored_price_differs")
        return added
