"""Read everything that a gain depends on, and save a new calculation."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict
from datetime import date
from decimal import Decimal

from ledger.assets.abroad import us_entries
from ledger.assets.bonds import bond_trades
from ledger.assets.entries import Found, Row, day, number
from ledger.errors import LedgerError
from ledger.gains.calculate import Calculation, Sources
from ledger.gains.facts import Event, Fact, Typed
from ledger.gains.lots import Lot
from ledger.models import FIRST_DAY
from ledger.storage.assets import AssetStore
from ledger.storage.database import Database

# Change it when the method changes, so that a result names its rules.
VERSION = "1"

# Cash has no gain, and the others have no rules for a sale yet.
_CATEGORIES = (
    "Equity funds",
    "Debt and savings funds",
    "Shares and ETFs",
    "Bonds",
    "US investments",
)
_CASH = "Cash held for investing"


class GainStore:
    def __init__(self, database: Database) -> None:
        self._db = database
        self._assets = AssetStore(database)

    def last_run(self) -> int:
        """The ledger run that the calculation is based on."""
        runs = self._db.rows("""SELECT run_id, state FROM ledger.runs
                                ORDER BY run_id DESC LIMIT 1""")
        if not runs or runs[0]["state"] != "completed":
            raise LedgerError("ledger_run_not_completed")
        return runs[0]["run_id"]

    def sources(self) -> Sources:
        source = self._assets.source
        entries = self._entries()
        us, bonds = Found(), Found()
        earlier = [
            entry
            for entry in (
                *bond_trades(source("bond_transactions"), bonds),
                *us_entries(source("us"), us),
            )
            if entry.entry_date < FIRST_DAY and entry.kind in ("buy", "sell")
        ]
        return Sources(
            events=[
                _event(row)
                for row in entries
                if row["category"] in _CATEGORIES
                and row["kind"] in ("buy", "sell")
            ],
            openings=[
                _event(row)
                for row in entries
                if row["category"] in _CATEGORIES and row["kind"] == "opening"
            ],
            typed=self._typed(),
            earlier=earlier,
            demat=source("demat"),
            trades=source("trades"),
            charges=self._charges(),
            broker_cash=source("broker_cash"),
            changes=source("holding_changes"),
            prices=self._prices(),
            accounts={
                identifier: row["name"]
                for row in self._db.rows(
                    "SELECT name, identifiers FROM ledger.holding_accounts"
                )
                for identifier in row["identifiers"]
            },
            folios=list(
                self._db.pages(
                    """SELECT statement_uuid || '/' || source_row_locator
                                  AS key,
                              account, isin, as_of, valuation::text, raw_cells
                       FROM source.asset_source_tracker
                       WHERE kind = 'fund_holding' AND units > 0""",
                    "key",
                )
            ),
            unknown_sales=sorted(
                {
                    _name(row["identifiers"])
                    for row in entries
                    if row["category"] not in (*_CATEGORIES, _CASH)
                    and row["kind"] == "sell"
                }
            ),
        )

    def save(self, calculation: Calculation, run_id: int) -> int | None:
        """Add a complete calculation. None when nothing has changed."""
        facts = [_plain(fact) for fact in calculation.facts]
        lots = [
            {"lot_no": number} | _lot_row(lot)
            for number, lot in enumerate(calculation.lots, 1)
        ]
        accounts = {
            row["name"]: row["holding_account_id"]
            for row in self._db.rows("""SELECT name, holding_account_id
                                        FROM ledger.holding_accounts""")
        }
        for row in (*facts, *lots):
            row["holding_account_id"] = accounts.get(row.pop("account"))
        result_hash = hashlib.sha256(
            json.dumps([VERSION, facts, lots], sort_keys=True).encode()
        ).hexdigest()
        with self._db.transaction():
            last = self._db.rows("""SELECT result_hash
                                    FROM ledger.gain_calculations
                                    ORDER BY calculation_id DESC LIMIT 1""")
            if last and last[0]["result_hash"] == result_hash:
                return None
            if self.last_run() != run_id:
                # The ledger changed while it was being read.
                raise LedgerError("ledger_run_not_completed")
            calculation_id = self._db.rows(
                """INSERT INTO ledger.gain_calculations
                       (run_id, result_hash, code_version)
                   VALUES (CAST(:run_id AS bigint), :result_hash, :version)
                   RETURNING calculation_id""",
                run_id=run_id,
                result_hash=result_hash,
                version=VERSION,
            )[0]["calculation_id"]
            self._add("entry_details", _DETAILS, calculation_id, facts)
            self._add("gain_lots", _LOTS, calculation_id, lots)
        return calculation_id

    def _add(
        self,
        table: str,
        columns: Mapping[str, str],
        calculation_id: int,
        rows: list[dict[str, object]],
    ) -> None:
        names = ", ".join(columns)
        types = ", ".join(f"{name} {kind}" for name, kind in columns.items())
        added = self._db.change_many(
            f"""INSERT INTO ledger.{table} (calculation_id, {names})
                SELECT {int(calculation_id)}, {names}
                FROM jsonb_to_recordset(CAST(:items AS jsonb)) AS r({types})""",
            rows,
        )
        if added != len(rows):
            raise LedgerError("calculation_not_complete")

    def _entries(self) -> list[Row]:
        return list(
            self._db.pages(
                """SELECT e.entry_id, e.asset_id, a.identifiers, c.category,
                          e.source_table, e.source_key, e.entry_date, e.kind,
                          e.units::text, e.amount::text, e.charges::text,
                          (SELECT sum(l.amount)::text FROM ledger.links AS l
                           WHERE l.entry_id = e.entry_id
                             AND l.status = 'confirmed') AS bank
                   FROM ledger.asset_entries AS e
                   JOIN ledger.assets AS a USING (asset_id)
                   JOIN ledger.categories AS c USING (category_id)""",
                "entry_id",
            )
        )

    def _typed(self) -> list[Typed]:
        return [
            Typed(
                row["transaction_id"],
                row["isin"],
                row["account"],
                day(row["transaction_date"]),
                number(row["units"]) * (-1 if row["kind"] == "sell" else 1),
                number(row["price"]),
                number(row["amount"]),
                number(row["stamp_duty"]),
                number(row["securities_tax"]),
                number(row["other_fees"]),
                row["kind"] == "opening",
            )
            for row in self._db.pages(
                """SELECT transaction_id, isin, account, transaction_date,
                          kind, units::text, price::text, amount::text,
                          stamp_duty::text, securities_tax::text,
                          other_fees::text
                   FROM source.investment_transactions""",
                "transaction_id",
            )
        ]

    def _charges(self) -> list[Row]:
        return list(
            self._db.pages(
                """SELECT statement_uuid || '/' || source_row_locator AS key,
                          statement_uuid, component, segment, amount::text
                   FROM source.charge_source_tracker
                   WHERE scope = 'segment'""",
                "key",
            )
        )

    def _prices(self) -> dict[str, dict[date, Decimal]]:
        prices: dict[str, dict[date, Decimal]] = defaultdict(dict)
        for row in self._db.pages(
            """SELECT isin || '/' || price_date AS key, isin, price_date,
                      price::text
               FROM source.fund_prices""",
            "key",
        ):
            prices[row["isin"]][day(row["price_date"])] = number(row["price"])
        return prices


_DETAILS = {
    "entry_id": "bigint",
    "holding_account_id": "integer",
    "trade_date": "date",
    "price": "numeric",
    "money": "numeric",
    "stamp_duty": "numeric",
    "securities_tax": "numeric",
    "exit_load": "numeric",
    "other_fees": "numeric",
    "unexplained": "numeric",
    "units_proof": "text",
    "date_proof": "text",
    "money_proof": "text",
    "reason_code": "text",
}
_LOTS = {
    "lot_no": "integer",
    "asset_id": "integer",
    "holding_account_id": "integer",
    "bought_entry_id": "bigint",
    "bought_table": "text",
    "bought_key": "text",
    "bought_on": "date",
    "units": "numeric",
    "cost": "numeric",
    "sold_entry_id": "bigint",
    "sold_on": "date",
    "received": "numeric",
}


def _name(identifiers: list[str]) -> str:
    """The ISIN, or else the identifier with a prefix."""
    for name in identifiers:
        if len(name) == 12 and name.startswith("IN") and name.isalnum():
            return name
    return next((name for name in identifiers if ":" in name), identifiers[0])


def _event(row: Row) -> Event:
    return Event(
        row["entry_id"],
        row["asset_id"],
        _name(row["identifiers"]),
        (
            (row["source_table"], row["source_key"])
            if row["source_table"]
            else None
        ),
        day(row["entry_date"]),
        number(row["units"]),
        number(row["amount"]),
        number(row["charges"]),
        number(row["bank"]),
    )


def _plain(row: Fact | Lot) -> dict[str, object]:
    """Numbers and dates as text, so that no digit is lost."""
    return {
        name: (
            format(value.normalize(), "f")
            if isinstance(value, Decimal)
            else str(value) if isinstance(value, date) else value
        )
        for name, value in asdict(row).items()
    }


def _lot_row(lot: Lot) -> dict[str, object]:
    row = _plain(lot)
    row["bought_table"], row["bought_key"] = row.pop("bought_source") or (
        None,
        None,
    )
    return row
