"""Read the rows of each kind of asset, and write ledger.asset_entries."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ledger.assets.entries import Entry, day, number
from ledger.matching.payments import PaymentLink
from ledger.storage.database import Database

_COLUMNS = (
    "asset_id",
    "entry_date",
    "kind",
    "units",
    "amount",
    "charges",
    "exchange_rate",
    "paid_from",
    "note",
)

# A short name for each query. The numbers are text, so no digit is lost.
SOURCES = {
    "metal_items": """
        SELECT item_code, metal, purity, weight::text, purchase_id,
               invested::text
        FROM source.v_metal_items""",
    "metal_purchases": """
        SELECT purchase_id, metal, purchased_on, metal_cost::text,
               stone_cost::text, making_charges::text, discount::text,
               tax::text
        FROM source.metal_purchases""",
    "retirement": """
        SELECT t.transaction_id, t.account, t.share, t.kind,
               t.transaction_date, t.salary_month, t.amount::text,
               t.bank_record_id,
               -- A passbook row has no slip of its own. The slip of its
               -- month can arrive before or after it.
               coalesce(t.salary_statement_uuid, (
                   SELECT s.statement_uuid FROM source.v_salary_by_month AS s
                   WHERE t.statement_uuid IS NOT NULL
                     AND s.month = t.salary_month AND s.provident_fund > 0
                   ORDER BY s.statement_uuid LIMIT 1
               )) AS salary_statement_uuid
        FROM source.retirement_transactions AS t""",
    "bonds": "SELECT bond_code, status FROM source.bonds",
    "bond_transactions": """
        SELECT transaction_id, bond_code, transaction_date, kind, units::text,
               price::text, amount::text, charges::text, bank_record_id
        FROM source.bond_transactions""",
    "us": """
        SELECT coalesce(u.statement_uuid::text, 'typed') || '/'
                   || u.source_row_locator AS source_key,
               u.kind, u.transaction_date, u.symbol, u.name,
               u.units::text, u.amount::text, u.currency, u.bank_record_id,
               t.amount::text AS bank_amount
        FROM source.us_transactions AS u
        LEFT JOIN source.source_tracker AS t
               ON t.source_record_id = u.bank_record_id""",
    "share_plan": """
        SELECT transaction_id, symbol, transaction_date, salary_month, kind,
               share, units::text, amount::text, exchange_rate::text,
               salary_statement_uuid
        FROM source.share_plan_transactions""",
    "pension_movements": """
        SELECT kind, tier, scheme, as_of, description, amount::text,
               units::text
        FROM source.v_pension_movements
        ORDER BY as_of, kind, tier, scheme, units""",
    "pension_holdings": """
        SELECT DISTINCT tier, scheme, as_of, units::text
        FROM source.pension_source_tracker
        WHERE kind = 'holding'""",
    "pension_payslips": """
        SELECT month, amount::text
        FROM source.salary_source_tracker
        WHERE category = 'pension' AND description LIKE 'NPS%'""",
    "fund_reports": """
        SELECT statement_uuid || '/' || source_row_locator AS source_key,
               report_type,
               (received_at AT TIME ZONE 'Asia/Kolkata')::date AS received_on,
               fund, units::text, amount::text, stamp_duty::text,
               exit_load::text, stt::text
        FROM source.investment_source_tracker
        WHERE report_type IN ('allotment', 'redemption')""",
    "demat": """
        SELECT statement_uuid, account, kind, isin, as_of, units::text,
               credit::text, debit::text, valuation::text, reason
        FROM source.asset_source_tracker
        WHERE isin IS NOT NULL""",
    "holding_changes": """
        SELECT change_id, kind, change_date, isin, units::text, cost::text
        FROM source.holding_changes""",
    "trades": """
        SELECT statement_uuid, trade_date, isin, side, quantity::text,
               net_value::text
        FROM source.trade_source_tracker
        WHERE isin IS NOT NULL""",
    "trade_charges": """
        SELECT statement_uuid, segment, amount::text
        FROM source.charge_source_tracker
        WHERE scope = 'segment'""",
    "broker_cash": """
        SELECT source_record_id, transaction_date, direction, amount::text,
               description, running_balance::text
        FROM source.source_tracker
        WHERE statement_type = 'broker_ledger'""",
}


@dataclass(frozen=True, slots=True)
class Asset:
    asset_id: int
    category_id: int
    identifiers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SavedEntry:
    entry_id: int
    values: tuple[object, ...]
    is_confirmed: bool


class AssetStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def assets(self) -> list[Asset]:
        """A person creates them. The job never does."""
        return [
            Asset(
                row["asset_id"], row["category_id"], tuple(row["identifiers"])
            )
            for row in self._db.rows(
                """SELECT asset_id, category_id, identifiers
                   FROM ledger.assets"""
            )
        ]

    def source(self, name: str) -> list[dict[str, Any]]:
        """All rows of one source, in pages because an answer is limited."""
        return list(
            self._db.pages(
                f"""SELECT row_number() OVER (ORDER BY s::text) AS page_key, s.*
                    FROM ({SOURCES[name]}) AS s""",
                "page_key",
            )
        )

    def entries(self) -> dict[tuple[str, str, int], SavedEntry]:
        return {
            (row["source_table"], row["source_key"], row["part_no"]): (
                SavedEntry(
                    row["entry_id"],
                    (
                        row["asset_id"],
                        day(row["entry_date"]),
                        row["kind"],
                        number(row["units"]),
                        number(row["amount"]),
                        number(row["charges"]),
                        number(row["exchange_rate"]),
                        row["paid_from"],
                        row["note"],
                    ),
                    row["is_confirmed"],
                )
            )
            for row in self._db.pages(
                """SELECT e.entry_id, e.asset_id, e.entry_date, e.kind,
                          e.units::text, e.amount::text, e.charges::text,
                          e.exchange_rate::text, e.paid_from, e.note,
                          e.source_table, e.source_key, e.part_no,
                          EXISTS (
                              SELECT 1 FROM ledger.links AS l
                              WHERE l.entry_id = e.entry_id
                                AND l.status = 'confirmed'
                          ) AS is_confirmed
                   FROM ledger.asset_entries AS e
                   -- A person typed the others.
                   WHERE e.source_table IS NOT NULL""",
                "entry_id",
            )
        }

    def add(self, entries: Iterable[Entry], assets: Mapping[str, int]) -> int:
        return self._db.change_many(
            f"""INSERT INTO ledger.asset_entries
                    (source_table, source_key, part_no, {", ".join(_COLUMNS)})
                SELECT source_table, source_key, part_no,
                       {", ".join(_COLUMNS)}
                {_ITEMS}""",
            [_item(entry, assets) for entry in entries],
        )

    def change(
        self, entries: Iterable[Entry], assets: Mapping[str, int]
    ) -> int:
        """A row of the source was corrected."""
        return self._db.change_many(
            f"""UPDATE ledger.asset_entries AS e
                SET {", ".join(f"{name} = r.{name}" for name in _COLUMNS)}
                {_ITEMS}
                WHERE e.source_table = r.source_table
                  AND e.source_key = r.source_key
                  AND e.part_no = r.part_no""",
            [_item(entry, assets) for entry in entries],
        )

    def suggest(self, links: Iterable[PaymentLink]) -> int:
        """A person confirms them until this kind of match is trusted."""
        return self._db.change_many(
            """INSERT INTO ledger.links
                   (transaction_id, entry_id, amount, found_by, reason)
               SELECT r.transaction_id, e.entry_id, r.amount, 'match',
                      r.reason
               FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(transaction_id bigint, source_table text,
                        source_key text, part_no smallint, amount numeric,
                        reason text)
               JOIN ledger.asset_entries AS e
                    USING (source_table, source_key, part_no)""",
            [
                {
                    "transaction_id": link.transaction.transaction_id,
                    **_key(link.entry),
                    "amount": link.amount,
                    "reason": link.reason,
                }
                for link in links
            ],
        )


_ITEMS = """FROM jsonb_to_recordset(CAST(:items AS jsonb))
                    AS r(source_table text, source_key text, part_no smallint,
                         asset_id integer, entry_date date, kind text,
                         units numeric, amount numeric, charges numeric,
                         exchange_rate numeric, paid_from text, note text)"""


def values_of(entry: Entry, asset_id: int) -> tuple[object, ...]:
    """In the order of the columns, to compare with a saved entry."""
    return (
        asset_id,
        entry.entry_date,
        entry.kind,
        entry.units,
        entry.amount,
        entry.charges,
        entry.exchange_rate,
        entry.paid_from,
        entry.note,
    )


def _key(entry: Entry) -> dict[str, object]:
    return dict(
        zip(("source_table", "source_key", "part_no"), entry.key, strict=True)
    )


def _item(entry: Entry, assets: Mapping[str, int]) -> dict[str, object]:
    return _key(entry) | dict(
        zip(_COLUMNS, values_of(entry, assets[entry.asset]), strict=True)
    )
