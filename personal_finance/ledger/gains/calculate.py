"""Calculate the cost and gain of all sales from the rows of every source."""

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from ledger.assets.demat import START
from ledger.assets.entries import (
    Entry,
    Row,
    cents,
    day,
    number,
    share_out,
)
from ledger.errors import LedgerError
from ledger.gains.facts import (
    Event,
    Fact,
    Prices,
    Typed,
    fund_fact,
    mark_switches,
    other_fact,
    pair_typed,
    share_fact,
)
from ledger.gains.lots import Demerger
from ledger.gains.lots import Event as LotEvent
from ledger.gains.lots import Lot, Move, Trade, match_lots
from ledger.models import FIRST_DAY, SourceKey

# CDSL can leave out the last decimals of a unit.
_SAME_UNITS = Decimal("0.01")
_DAYS = 10
# A trade reaches CDSL some days later.
_DAYS_TO_SETTLE = 7
_BROKER = "broker:zerodha"
_US = "us"
_BROKER_TABLES = ("trade_source_tracker", "investment_source_tracker")
_OPTIONS = "Futures and Options"
_MONEY = re.compile(r"^\d+\.\d\d$")
_DEMAT_FEE = re.compile(
    r"^DP Charges for Sale of .* on (\d\d/\d\d/\d{4}|\d{4}-\d\d-\d\d)$"
)


@dataclass(frozen=True, slots=True)
class Sources:
    """Everything that the calculation reads."""

    events: Sequence[Event]
    # The opening entries of the same assets.
    openings: Sequence[Event]
    typed: Sequence[Typed]
    # Bonds and US shares from before the ledger starts.
    earlier: Sequence[Entry]
    demat: Sequence[Row]
    trades: Sequence[Row]
    charges: Sequence[Row]
    broker_cash: Sequence[Row]
    changes: Sequence[Row]
    prices: Mapping[str, Prices]
    # The name of the account for each identifier.
    accounts: Mapping[str, str]
    # The holdings of folios, with every cell that CDSL prints.
    folios: Sequence[Row] = ()
    # Assets that were sold, but have no rules yet.
    unknown_sales: Sequence[str] = ()


@dataclass(slots=True)
class Calculation:
    events: Sequence[Event] = ()
    facts: list[Fact] = field(default_factory=list)
    lots: list[Lot] = field(default_factory=list)
    # Findings that belong to an asset or a source row, with a fixed reason.
    findings: list[tuple[str, str]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Arrival:
    isin: str
    on: date
    units: Decimal
    account: str


def calculate(sources: Sources) -> Calculation:
    result = Calculation(sources.events)
    result.findings += [
        (name, "rules_missing") for name in sources.unknown_sales
    ]
    asset_of = {
        event.name: event.asset_id
        for event in (*sources.events, *sources.openings)
    }
    pairs, left = pair_typed(sources.events, sources.typed)
    arrivals, moves = _read_demat(sources, asset_of, result.findings)
    facts = _facts(sources, pairs, arrivals)
    earlier = _earlier(sources, left, asset_of, arrivals, result.findings)
    differ = _not_as_opening(earlier, moves, sources.openings)
    result.findings += [(name, "lots_differ") for name in sorted(differ)]
    bad = {asset_of[name] for name in differ}
    trades = [
        Trade(
            event.asset_id,
            facts[event.entry_id].account,
            facts[event.entry_id].trade_date,
            event.units,
            facts[event.entry_id].money,
            event.entry_id,
        )
        for event in sources.events
    ]
    demergers = _demergers(sources.changes, asset_of, result.findings)
    # A wrong parent makes the new shares wrong as well.
    bad |= {
        part[0]
        for item in demergers
        if item.asset_id in bad
        for part in item.parts
    }
    events = [
        event
        for event in (*earlier, *trades, *moves, *demergers)
        if event.asset_id not in bad
    ]
    found = match_lots(events)
    result.lots = found.sold + found.held
    differ = _compare_with_cdsl(sources, asset_of, events) - differ
    result.findings += [(name, "units_differ") for name in sorted(differ)]
    wrong_cost = _compare_printed_cost(sources, asset_of, events)
    result.findings += [
        (name, "printed_cost_differs") for name in sorted(wrong_cost)
    ]
    no_cost = {lot.sold_entry_id for lot in found.sold if lot.cost is None}
    for event in sources.events:
        fact = facts[event.entry_id]
        # The first reason is the one that matters most.
        reasons = (
            ("lots_differ", event.asset_id in bad),
            ("units_missing", event.entry_id in found.without_units),
            ("cost_missing", event.entry_id in no_cost),
            ("units_differ", event.name in differ),
            ("printed_cost_differs", event.name in wrong_cost),
            (fact.reason_code, True),
        )
        reason = next(code for code, is_true in reasons if is_true)
        result.facts.append(replace(fact, reason_code=reason))
    return result


def _facts(
    sources: Sources,
    pairs: Mapping[int, Typed],
    arrivals: list[_Arrival],
) -> dict[int, Fact]:
    costs = _contract_costs(sources.trades, sources.charges)
    fees = _demat_fees(sources.broker_cash, sources.events)
    facts = {}
    for event in sorted(
        sources.events, key=lambda e: (e.entry_date, e.entry_id)
    ):
        typed = pairs.get(event.entry_id)
        table = event.source[0] if event.source else None
        arrival = _take_arrival(
            event.name, event.entry_date, event.units, arrivals
        )
        arrived_on = arrival.on if arrival else None
        if table == "trade_source_tracker":
            fact = share_fact(
                event,
                *costs[event.source[1]],
                fees.get(event.entry_id),
                arrived_on,
            )
        elif event.name.startswith("bond:"):
            fact = other_fact(event, "typed")
        elif event.name.startswith("us:"):
            fact = other_fact(event, "report")
        else:
            fact = fund_fact(
                event, typed, arrived_on, sources.prices.get(event.name, {})
            )
        account = None
        if event.name.startswith("us:"):
            account = sources.accounts.get(_US)
        elif arrival:
            account = sources.accounts.get(arrival.account)
        elif typed and typed.account:
            account = typed.account
        elif table in _BROKER_TABLES:
            account = sources.accounts.get(_BROKER)
        if account is None and not event.name.startswith("bond:"):
            # Each bond is on its own, so its account changes nothing.
            fact = replace(fact, reason_code="account_missing")
        facts[event.entry_id] = replace(fact, account=account)
    return mark_switches(sources.events, facts)


def _earlier(
    sources: Sources,
    left: Iterable[Typed],
    asset_of: Mapping[str, int],
    arrivals: list[_Arrival],
    findings: list[tuple[str, str]],
) -> list[Trade]:
    """The purchases and sales before the ledger starts."""
    trades = []
    for row in left:
        if row.isin not in asset_of:
            # It was completely sold before the ledger starts.
            if row.on >= FIRST_DAY:
                findings.append((row.isin, "entry_missing"))
            continue
        if row.on >= FIRST_DAY:
            findings.append((row.isin, "entry_missing"))
            continue
        arrival = _take_arrival(row.isin, row.on, row.units, arrivals)
        trades.append(
            Trade(
                asset_of[row.isin],
                row.account
                or (
                    sources.accounts.get(arrival.account) if arrival else None
                ),
                row.on,
                row.units,
                row.money,
                source=("investment_transactions", str(row.transaction_id)),
                is_opening=row.is_opening,
            )
        )
    for entry in sources.earlier:
        if entry.asset in asset_of:
            trades.append(
                Trade(
                    asset_of[entry.asset],
                    (
                        sources.accounts.get(_US)
                        if entry.asset.startswith("us:")
                        else None
                    ),
                    entry.entry_date,
                    entry.units,
                    (
                        None
                        if entry.amount is None
                        else entry.amount + (entry.charges or 0)
                    ),
                    source=entry.source,
                )
            )
    known = {trade.asset_id for trade in trades}
    for event in sources.openings:
        if event.asset_id not in known:
            # Only the units are known, and sometimes their total cost.
            trades.append(
                Trade(
                    event.asset_id,
                    _held_in(event.name, sources),
                    START,
                    event.units,
                    event.amount,
                    source=event.source,
                    is_opening=True,
                )
            )
    return trades


def _held_in(name: str, sources: Sources) -> str | None:
    """The only account that held it on the day before the ledger starts."""
    accounts = {
        row["account"]
        for row in sources.demat
        if row["isin"] == name
        and number(row["units"])
        and day(row["as_of"]) == START
    }
    return sources.accounts.get(accounts.pop()) if len(accounts) == 1 else None


def _not_as_opening(
    earlier: Iterable[Trade], moves: Iterable[Move], openings: Iterable[Event]
) -> set[str]:
    """Compare what the earlier trades leave with the opening units."""
    left: dict[int, Decimal] = defaultdict(Decimal)
    for lot in match_lots(
        [*earlier, *(move for move in moves if move.on < FIRST_DAY)]
    ).held:
        left[lot.asset_id] += lot.units
    opened = {event.asset_id: event for event in openings}
    return {
        event.name
        for event in opened.values()
        if abs(left[event.asset_id] - event.units) > _SAME_UNITS
    }


def _read_demat(
    sources: Sources,
    asset_of: Mapping[str, int],
    findings: list[tuple[str, str]],
) -> tuple[list[_Arrival], list[Move]]:
    """Units that CDSL received or sent, and moves between own accounts."""
    counted: dict[tuple, Counter[str]] = defaultdict(Counter)
    for row in sources.demat:
        if row["kind"] not in ("movement", "fund_movement"):
            continue
        if row["isin"] not in asset_of:
            continue
        units = number(row["credit"]) or -number(row["debit"])
        counted[
            row["isin"],
            day(row["as_of"]),
            units,
            row["account"],
            (row["reason"] or "").startswith("OF-"),
        ][row["statement_uuid"]] += 1
    arrivals, own = [], defaultdict(list)
    for (isin, on, units, account, is_own), seen in sorted(counted.items()):
        # Two statements can print the same movement.
        for _ in range(max(seen.values())):
            if is_own:
                own[isin, on, abs(units)].append((units > 0, account))
            else:
                arrivals.append(_Arrival(isin, on, units, account))
    moves = []
    for (isin, on, units), sides in sorted(own.items()):
        sent = [account for is_in, account in sides if not is_in]
        received = [account for is_in, account in sides if is_in]
        if len(sent) != 1 or len(received) != 1:
            findings.append((isin, "move_incomplete"))
            continue
        moves.append(
            Move(
                asset_of[isin],
                on,
                units,
                *(
                    sources.accounts.get(name, name)
                    for name in sent + received
                ),
            )
        )
    return arrivals, moves


def _take_arrival(
    isin: str, on: date, units: Decimal, arrivals: list[_Arrival]
) -> _Arrival | None:
    """The movement in CDSL of a trade. Each one is used once."""
    found = min(
        (
            item
            for item in arrivals
            if item.isin == isin
            and abs(item.units - units) <= _SAME_UNITS
            and abs((item.on - on).days) <= _DAYS
        ),
        key=lambda item: abs((item.on - on).days),
        default=None,
    )
    if found is not None:
        arrivals.remove(found)
    return found


def _contract_costs(
    trades: Iterable[Row], charges: Iterable[Row]
) -> dict[str, tuple[Decimal, Decimal]]:
    """Stamp duty and securities tax of each share, day and side."""
    printed: dict[str, list[Decimal]] = defaultdict(lambda: [Decimal(0)] * 2)
    for charge in charges:
        if charge["segment"] == _OPTIONS:
            continue
        name = charge["component"].upper()
        for place, start in enumerate(("STAMP DUTY", "SECURITIES TRANS")):
            if name.startswith(start):
                printed[charge["statement_uuid"]][place] -= number(
                    charge["amount"]
                )
    notes: dict[str, list[Row]] = defaultdict(list)
    for trade in trades:
        if trade["isin"] and day(trade["trade_date"]) >= FIRST_DAY:
            notes[trade["statement_uuid"]].append(trade)
    costs: dict[str, tuple[Decimal, Decimal]] = defaultdict(
        lambda: (Decimal(0), Decimal(0))
    )
    for statement, rows in sorted(notes.items()):
        weights = [abs(number(row["net_value"])) for row in rows]
        parts = zip(
            *(share_out(total, weights) for total in printed[statement]),
            strict=True,
        )
        for row, (duty, tax) in zip(rows, parts, strict=True):
            key = f"{row['trade_date']}/{row['isin']}/{row['side']}"
            old = costs[key]
            costs[key] = old[0] + duty, old[1] + tax
    return costs


def _demat_fees(
    rows: Iterable[Row], events: Iterable[Event]
) -> dict[int, Decimal]:
    """The broker takes one equal fee for each share that is sold on a day."""
    printed: dict[date, list[Decimal]] = defaultdict(list)
    for row in rows:
        if found := _DEMAT_FEE.match(row["description"]):
            text = found[1]
            if "/" in text:
                text = "-".join(reversed(text.split("/")))
            printed[date.fromisoformat(text)].append(number(row["amount"]))
    sold: dict[date, list[int]] = defaultdict(list)
    for event in events:
        if (
            event.units < 0
            and event.source
            and event.source[0] == "trade_source_tracker"
        ):
            sold[event.entry_date].append(event.entry_id)
    return {
        entry_id: printed[on][0]
        for on, entries in sold.items()
        if len(printed[on]) == len(entries) and len(set(printed[on])) == 1
        for entry_id in entries
    }


def _demergers(
    changes: Iterable[Row],
    asset_of: Mapping[str, int],
    findings: list[tuple[str, str]],
) -> list[Demerger]:
    days: dict[date, list[Row]] = defaultdict(list)
    for row in changes:
        if row["kind"] != "opening" and row["isin"] in asset_of:
            days[day(row["change_date"])].append(row)
    result = []
    for on, rows in sorted(days.items()):
        parents = [row for row in rows if not number(row["units"])]
        parts = [row for row in rows if number(row["units"])]
        if len(parents) != 1 or sum(number(row["cost"]) for row in rows):
            findings += [(row["isin"], "demerger_differs") for row in rows]
            continue
        result.append(
            Demerger(
                asset_of[parents[0]["isin"]],
                on,
                tuple(
                    (
                        asset_of[row["isin"]],
                        number(row["units"]),
                        number(row["cost"]),
                    )
                    for row in parts
                ),
            )
        )
    return result


def _compare_with_cdsl(
    sources: Sources,
    asset_of: Mapping[str, int],
    events: Collection[LotEvent],
) -> set[str]:
    """Compare the units of each account on the last day that CDSL prints."""
    printed: dict[tuple[str, date], dict[str, Decimal]] = defaultdict(dict)
    for row in sources.demat:
        if row["kind"] in ("holding", "fund_holding"):
            units = number(row["units"]) or Decimal(0)
            printed[row["account"], day(row["as_of"])][row["isin"]] = units
    last = {account: on for account, on in sorted(printed)}
    differ = set()
    for account, on in last.items():
        name = sources.accounts.get(account)
        wanted = printed[account, on]
        open_isins = {
            isin for isin in asset_of if not isin.startswith(("bond:", "us:"))
        }
        for days in range(-_DAYS_TO_SETTLE, _DAYS_TO_SETTLE + 1):
            held: dict[int, Decimal] = defaultdict(Decimal)
            for lot in match_lots(
                event
                for event in events
                if event.on
                <= on + timedelta(days=days * isinstance(event, Trade))
            ).held:
                if lot.account == name:
                    held[lot.asset_id] += lot.units
            open_isins = {
                isin
                for isin in open_isins
                if abs(held[asset_of[isin]] - wanted.get(isin, 0))
                > _SAME_UNITS
            }
        if name is not None:
            differ |= open_isins
    return differ


def _compare_printed_cost(
    sources: Sources,
    asset_of: Mapping[str, int],
    events: Collection[LotEvent],
) -> set[str]:
    """CDSL prints what the units left in a folio cost, each month."""
    differ = set()
    for row in sources.folios:
        name, isin = sources.accounts.get(row["account"]), row["isin"]
        if name is None or isin not in asset_of or isin in differ:
            continue
        mine = [event for event in events if event.asset_id == asset_of[isin]]
        on, printed = day(row["as_of"]), printed_cost(row)
        if not any(
            _cost_on(mine, name, on + timedelta(days=days)) == printed
            for days in range(-_DAYS_TO_SETTLE, _DAYS_TO_SETTLE + 1)
        ):
            differ.add(isin)
    return differ


def _cost_on(
    events: Iterable[LotEvent], account: str, on: date
) -> Decimal | None:
    costs = [
        lot.cost
        for lot in match_lots(event for event in events if event.on <= on).held
        if lot.account == account
    ]
    return None if None in costs else cents(sum(costs, Decimal(0)))


def printed_cost(row: Row) -> Decimal:
    """The layouts differ, but the cost is always printed before the value."""
    cells = [
        cell.replace(",", "").replace("\N{SOFT HYPHEN}", "").strip()
        for cell in row["raw_cells"]
    ]
    value = number(row["valuation"])
    places = [
        place
        for place, cell in enumerate(cells)
        if _MONEY.match(cell) and Decimal(cell) == value
    ]
    if len(places) != 1 or not _MONEY.match(cells[places[0] - 1]):
        raise LedgerError("folio_cost_unreadable")
    return Decimal(cells[places[0] - 1])


def financial_year(on: date) -> str:
    """Like FY2025-26, from 1 April to 31 March."""
    start = on.year - (on.month < 4)
    return f"FY{start}-{(start + 1) % 100:02}"
