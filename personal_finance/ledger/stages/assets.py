"""Fill the assets, and link each purchase and sale to its payment."""

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from decimal import Decimal

from ledger.assets.abroad import read_share_plan, read_us_account
from ledger.assets.bonds import read_bonds
from ledger.assets.demat import Demat
from ledger.assets.entries import Entry, Found
from ledger.assets.funds import plain_name, read_funds
from ledger.assets.metals import read_metals
from ledger.assets.retirement import read_nps, read_provident_funds
from ledger.assets.shares import BROKER, read_broker_cash, read_shares
from ledger.categories.book import CategoryBook
from ledger.categories.rules import Rulebook
from ledger.logs import log_event
from ledger.matching.payments import (
    EntryKey,
    PaymentLink,
    group_bills,
    match_payments,
    share_payments,
    sources_of,
)
from ledger.models import (
    Category,
    Decision,
    Link,
    OpenRecord,
    RunContext,
    SourceKey,
    StageResult,
    Transaction,
)
from ledger.storage.assets import Asset, AssetStore, values_of
from ledger.storage.categories import CategoryStore
from ledger.storage.links import LinkStore
from ledger.storage.transactions import TransactionStore

logger = logging.getLogger(__name__)

_FUNDS = ("Equity funds", "Debt and savings funds")
_EXCHANGE = ("Shares", "Index ETF", "Liquid ETF", "Gold and silver ETF")
_INVESTING = ("investment", "redemption")
_METALS = {"gold": "Physical gold", "silver": "Physical silver"}
# A sale reaches CDSL some days after the trade or the email.
_DAYS_TO_SETTLE = 7
_SAME_UNITS = Decimal("0.01")
# Interest or a fee can be a part of a linked payment, but not more.
_WHOLE = Decimal("0.95")

CategoryOf = Callable[[Transaction], Category | None]


class FillAssets:
    name = "fill_assets"
    output_table = "asset_entries"

    def __init__(
        self,
        store: AssetStore,
        transactions: TransactionStore,
        links: LinkStore,
        categories: CategoryStore,
    ) -> None:
        self._store = store
        self._transactions = transactions
        self._links = links
        self._categories = categories

    def run(self, context: RunContext) -> StageResult:
        assets = self._store.assets()
        if not assets:
            # A person adds the assets first.
            log_event(logger, "no_assets")
            return StageResult()
        book = self._categories.book()
        by_name = {name: item for item in assets for name in item.identifiers}
        kinds = self._read(by_name, book)
        problems: dict[SourceKey, str] = {}
        entries: list[Entry] = []
        for found in kinds.values():
            problems |= found.problems
            entries += _known(found, by_name, problems)
        added, changed = self._save(entries, by_name, problems, context)
        links_added = self._link(
            entries, kinds, by_name, book, problems, context
        )
        # Read again, so that the category always follows the stored links.
        decided = self._decide(assets, book)
        waiting = tuple(
            OpenRecord(source, reason, "waiting")
            for source, reason in sorted(problems.items())
            if context.includes(source)
        )
        log_event(
            logger,
            "assets_filled",
            assets=len(assets),
            entries={
                kind: len(found.entries) for kind, found in kinds.items()
            },
            added=added,
            changed=changed,
            links_added=links_added,
            categories_changed=decided,
        )
        return StageResult(
            records_read=len(entries),
            added=added,
            changed=changed + links_added + decided,
            open_records=waiting,
        )

    def _read(
        self, by_name: Mapping[str, Asset], book: CategoryBook
    ) -> dict[str, Found]:
        """Read only the kinds that a person added an asset for."""
        source = self._store.source
        prefixes = {name.partition(":")[0] for name in by_name if ":" in name}
        funds, shares = {}, set()
        for name, asset in by_name.items():
            category = book.get(asset.category_id)
            isin = next(
                (item for item in asset.identifiers if _is_isin(item)), None
            )
            if isin is None:
                continue
            if category.category in _FUNDS:
                funds[plain_name(name)] = isin
            elif category.sub_category in _EXCHANGE:
                shares.add(isin)
        kinds: dict[str, Found] = {}
        if "metal" in prefixes:
            kinds["metals"] = read_metals(
                source("metal_items"), source("metal_purchases")
            )
        demat = Demat(source("demat") if funds or shares else ())
        if funds:
            kinds["funds"] = read_funds(source("fund_reports"), demat, funds)
        if prefixes & {"ppf", "epf"}:
            kinds["provident_funds"] = read_provident_funds(
                source("retirement")
            )
        if "bond" in prefixes:
            kinds["bonds"] = read_bonds(
                source("bonds"), source("bond_transactions")
            )
        if "us" in prefixes:
            kinds["us"] = read_us_account(source("us"))
        if "nps" in prefixes:
            kinds["nps"] = read_nps(
                source("pension_movements"),
                source("pension_holdings"),
                source("pension_payslips"),
            )
        if "plan" in prefixes:
            kinds["share_plan"] = read_share_plan(source("share_plan"))
        if shares:
            kinds["shares"] = read_shares(
                source("trades"),
                source("trade_charges"),
                source("holding_changes"),
                demat,
                shares,
            )
        if BROKER in by_name:
            kinds["broker_cash"] = read_broker_cash(source("broker_cash"))
        return kinds

    def _save(
        self,
        entries: Iterable[Entry],
        by_name: Mapping[str, Asset],
        problems: dict[SourceKey, str],
        context: RunContext,
    ) -> tuple[int, int]:
        saved = self._store.entries()
        ids = {name: item.asset_id for name, item in by_name.items()}
        new, corrected = [], []
        keys = set()
        for entry in entries:
            keys.add(entry.key)
            old = saved.get(entry.key)
            if old is None:
                if context.includes(entry.source):
                    new.append(entry)
            elif old.values != values_of(entry, ids[entry.asset]):
                if old.is_confirmed:
                    problems[entry.source] = "source_changed"
                elif context.includes(entry.source):
                    corrected.append(entry)
        for table, key, _ in saved.keys() - keys:
            # The job cannot delete. A person must look at it.
            problems.setdefault((table, key), "source_gone")
        return self._store.add(new, ids), self._store.change(corrected, ids)

    def _link(
        self,
        entries: list[Entry],
        kinds: Mapping[str, Found],
        by_name: Mapping[str, Asset],
        book: CategoryBook,
        problems: dict[SourceKey, str],
        context: RunContext,
    ) -> int:
        key_of = {
            item.entry_id: key for key, item in self._store.entries().items()
        }
        by_key = {entry.key: entry for entry in entries}
        links = self._links.all()
        rejected = frozenset(
            (link.transaction_id, key_of[link.entry_id])
            for link in links
            if link.status == "rejected" and link.entry_id in key_of
        )
        linked: dict[EntryKey, Decimal] = defaultdict(Decimal)
        used: dict[int, set[EntryKey | None]] = defaultdict(set)
        for link in links:
            if link.status == "rejected":
                continue
            key = key_of.get(link.entry_id)
            used[link.transaction_id].add(key)
            if link.other_transaction_id is not None:
                used[link.other_transaction_id].add(None)
            if key is not None:
                linked[key] += link.amount
        category_of = self._categories_of(book)
        rows = [
            row
            for row in self._transactions.all()
            if row.match_state != "review" and row.currency == "INR"
        ]

        def fit(row: Transaction, entry: Entry) -> int | None:
            wanted = book.get(by_name[entry.asset].category_id)
            return _fit(category_of(row), wanted, row, entry)

        new = match_payments(
            [entry for entry in entries if entry.key not in linked],
            [row for row in rows if row.transaction_id not in used],
            fit,
            rejected,
        )
        for entry in entries:
            if entry.payment is not None and entry.key in linked:
                expected = entry.payment.amount
                if abs(linked[entry.key] - expected) > max(
                    Decimal(1), expected * Decimal("0.01")
                ):
                    problems.setdefault(entry.source, "payments_differ")
        if "metals" in kinds:
            new += self._bill_links(
                kinds["metals"],
                by_key,
                rows,
                used,
                category_of,
                rejected,
                problems,
            )
        new = [link for link in new if context.includes(*sources_of(link))]
        done = {link.entry.key for link in new} | linked.keys()
        for entry in entries:
            if entry.payment is not None and entry.key not in done:
                problems.setdefault(entry.source, "payment_missing")
        by_id = {row.transaction_id: row for row in rows}
        for transaction_id, key in [
            *(
                (link.transaction.transaction_id, link.entry.key)
                for link in new
            ),
            *((number, key) for number, keys in used.items() for key in keys),
        ]:
            row, entry = by_id.get(transaction_id), by_key.get(key)
            if (
                row is not None
                and entry is not None
                and entry.payment is not None
                and entry.payment.interest
                and row.decided_by != "person"
                and row.amount > entry.payment.amount
            ):
                # A person can split it, so that the interest is income.
                problems.setdefault(row.source, "interest_included")
        paying = {link.transaction.transaction_id for link in new} | {
            key for key, found in used.items() if found
        }
        if "funds" in kinds:
            for row in rows:
                category = category_of(row)
                if (
                    row.transaction_id not in paying
                    and category is not None
                    and category.needs_match
                    and category.type in _INVESTING
                ):
                    problems.setdefault(row.source, "order_missing")
        return self._store.suggest(new)

    def _bill_links(
        self,
        metals: Found,
        by_key: Mapping[EntryKey, Entry],
        rows: list[Transaction],
        used: Mapping[int, set[EntryKey | None]],
        category_of: CategoryOf,
        rejected: frozenset[tuple[int, EntryKey]],
        problems: dict[SourceKey, str],
    ) -> list[PaymentLink]:
        """Compare all bills each time, and add only the missing links."""
        new: list[PaymentLink] = []
        for metal, sub_category in _METALS.items():
            # Something else may already use a payment.
            paid = [
                row
                for row in rows
                if row.direction == "debit"
                and (category := category_of(row)) is not None
                and category.sub_category == sub_category
                and None not in used.get(row.transaction_id, ())
            ]
            bills = [bill for bill in metals.bills if bill.metal == metal]
            for group in group_bills(bills, paid):
                if not group.bills:
                    for row in group.rows:
                        problems[row.source] = "bill_missing"
                    continue
                links = share_payments(group) if group.agrees else []
                pairs = {
                    (link.transaction.transaction_id, link.entry.key)
                    for link in links
                }
                # An older link can come from before a bill was corrected.
                saved = {
                    (row.transaction_id, key)
                    for row in group.rows
                    for key in used.get(row.transaction_id, ())
                }
                if not group.agrees or pairs & rejected or saved - pairs:
                    for bill in group.bills:
                        problems.setdefault(bill.source, "payments_differ")
                    for row in group.rows:
                        problems.setdefault(row.source, "payments_differ")
                    continue
                new += [
                    link
                    for link in links
                    if link.entry.key in by_key
                    and link.entry.key
                    not in used.get(link.transaction.transaction_id, ())
                ]
        return new

    def _categories_of(self, book: CategoryBook) -> CategoryOf:
        """The category of a row, before the rules of this run are saved."""
        rules = Rulebook(self._categories.approved_rules(), book)
        known: dict[int, Category | None] = {}

        def category_of(row: Transaction) -> Category | None:
            if row.transaction_id not in known:
                if not row.is_open:
                    known[row.transaction_id] = book.get(row.category_id)
                else:
                    decision = rules.decide(row)
                    known[row.transaction_id] = (
                        book.get(decision.category_id)
                        if isinstance(decision, Decision)
                        else None
                    )
            return known[row.transaction_id]

        return category_of

    def _decide(self, assets: list[Asset], book: CategoryBook) -> int:
        """A linked payment takes the category of what it paid for."""
        asset_of_entry = {
            item.entry_id: item.values[0]
            for item in self._store.entries().values()
        }
        category_of_asset = {
            item.asset_id: book.get(item.category_id) for item in assets
        }
        by_payment: dict[int, list[Link]] = defaultdict(list)
        for link in self._links.all():
            if link.status != "rejected" and link.entry_id in asset_of_entry:
                by_payment[link.transaction_id].append(link)
        decisions: dict[int, Decision | None] = {}
        for row in self._transactions.all():
            if row.decided_by == "person":
                continue
            found = by_payment.get(row.transaction_id, [])
            chosen = {
                category_of_asset[asset_of_entry[link.entry_id]]
                for link in found
            }
            whole = sum((link.amount for link in found), Decimal(0))
            if len(chosen) == 1 and whole >= row.amount * _WHOLE:
                category = chosen.pop()
                if row.direction == "credit":
                    category = book.named(
                        "redemption", category.category, category.sub_category
                    )
                decision = Decision(
                    category.category_id,
                    (
                        "confirmed"
                        if all(link.status == "confirmed" for link in found)
                        else "suggested"
                    ),
                    "match",
                    found[0].reason,
                )
                if decision.differs_from(row):
                    decisions[row.transaction_id] = decision
            elif (
                row.decided_by == "match"
                and book.get(row.category_id).type in _INVESTING
            ):
                # The link was rejected, so the rules may decide again.
                decisions[row.transaction_id] = None
        return self._transactions.decide(decisions)


def _known(
    found: Found, by_name: Mapping[str, Asset], problems: dict[SourceKey, str]
) -> list[Entry]:
    """Leave out entries without an asset, and compare the units."""
    entries = []
    for entry in found.entries:
        if entry.asset in by_name:
            entries.append(entry)
        else:
            problems[entry.source] = "asset_missing"
    for name, (when, printed) in found.printed.items():
        if name not in by_name:
            continue
        held = {
            sum(
                (
                    entry.units
                    for entry in entries
                    if entry.asset == name
                    and entry.entry_date <= when + timedelta(days=days)
                ),
                Decimal(0),
            )
            for days in range(-_DAYS_TO_SETTLE, _DAYS_TO_SETTLE + 1)
        }
        if all(abs(units - printed) > _SAME_UNITS for units in held):
            problems["ledger.assets", name] = "units_differ"
    return entries


def _fit(
    found: Category | None, wanted: Category, row: Transaction, entry: Entry
) -> int | None:
    """How well the text of a payment fits an asset."""
    if found is None:
        # A round amount without any text could be anything.
        is_clear = not entry.payment.needs_rule and row.amount % 100
        return 2 if is_clear else None
    if found.category == wanted.category or _singular(
        found.sub_category
    ) == _singular(wanted.sub_category):
        return 0
    return 1 if found.needs_match else None


def _singular(name: str) -> str:
    """The income of a bond is called "Corporate bond", without an s."""
    return name.removesuffix("s")


def _is_isin(name: str) -> bool:
    return len(name) == 12 and name.startswith("IN") and name.isalnum()
