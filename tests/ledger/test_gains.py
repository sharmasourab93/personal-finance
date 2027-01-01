"""The cost and gain of each sale, with made-up purchases and sales."""

import random
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal as D
from unittest.mock import MagicMock, patch

import pytest

from ledger import calculate_gains
from ledger.assets.entries import Entry
from ledger.errors import LedgerError
from ledger.gains.calculate import (
    Sources,
    calculate,
    financial_year,
    printed_cost,
)
from ledger.gains.facts import (
    Event,
    Typed,
    fund_fact,
    pair_typed,
    stamp_duty,
)
from ledger.gains.lots import Demerger, Move, Trade, match_lots

FUND, OTHER, SHARE, CHILD = (
    "INF000000001",
    "INF000000002",
    "INE000000001",
    "INE000000002",
)
CDSL, REPORT = "asset_source_tracker", "investment_source_tracker"


def buy(on, units, money, account="A", asset=1, **more):
    known = None if money is None else D(money)
    return Trade(asset, account, on, D(units), known, **more)


def sell(on, units, money, entry_id, account="A", asset=1):
    return buy(on, -D(units), money, account, asset, entry_id=entry_id)


def gains(lots):
    return [
        None if lot.cost is None else lot.received - lot.cost
        for lot in lots.sold
    ]


def test_the_example_of_the_design():
    lots = match_lots(
        [
            sell(date(2026, 8, 3), 120, "1559.98", 3, "B"),
            Move(1, date(2026, 2, 2), D(150), "A", "B"),
            buy(date(2026, 1, 5), 100, "1200"),
            buy(date(2025, 6, 2), 100, "1000"),
        ]
    )
    assert [(lot.bought_on, lot.units, lot.cost) for lot in lots.sold] == [
        (date(2025, 6, 2), 100, 1000),
        (date(2026, 1, 5), 20, 240),
    ]
    assert sum(gains(lots)) == D("319.98")
    assert sorted((lot.account, lot.units, lot.cost) for lot in lots.held) == [
        ("A", 50, 600),
        ("B", 30, 360),
    ]


@pytest.mark.parametrize("seed", range(40))
def test_units_and_costs_always_add_up(seed):
    """Whatever happens, nothing is lost and nothing is used twice."""
    chance = random.Random(seed)
    held = {"A": D(0), "B": D(0)}
    events, paid, received, sold = [], D(0), D(0), D(0)
    for number in range(60):
        on = date(2025, 4, 1) + timedelta(days=number)
        account = chance.choice("AB")
        units = D(chance.randint(1, 99_999)) / 1000
        money = D(chance.randint(1, 9_999_999)) / 100
        kind = chance.choice(("buy", "buy", "sell", "move"))
        if kind == "buy":
            events.append(buy(on, units, money, account, entry_id=number))
            held[account] += units
            paid += money
        elif units <= held[account]:
            held[account] -= units
            if kind == "sell":
                events.append(sell(on, units, money, number, account))
                received += money
                sold += units
            else:
                target = "B" if account == "A" else "A"
                events.append(Move(1, on, units, account, target))
                held[target] += units
    lots = match_lots(events)
    assert not lots.without_units
    assert sum(lot.cost for lot in lots.sold + lots.held) == paid
    assert sum(lot.received for lot in lots.sold) == received
    assert sum(lot.units for lot in lots.sold) == sold
    for account, units in held.items():
        assert units == sum(
            lot.units for lot in lots.held if lot.account == account
        )


def test_one_account_never_pays_for_a_sale_in_another():
    day = date(2025, 6, 2)
    lots = match_lots(
        [
            buy(day, 10, 100),
            sell(day, 5, 60, 2, "B"),
            buy(day, 10, 100, "B", asset=2, entry_id=3),
            sell(day, 5, 60, 4, "B", asset=2),
        ]
    )
    assert lots.without_units == {2}
    assert [lot.sold_entry_id for lot in lots.sold] == [4]


def test_missing_units_make_everything_after_it_uncertain():
    day = date(2025, 6, 2)
    lots = match_lots(
        [
            buy(day, 10, 100),
            Move(1, day, D(11), "A", "B"),
            buy(day + timedelta(1), 10, 100, "B"),
            sell(day + timedelta(2), 1, 20, 2),
            sell(day + timedelta(2), 1, 20, 3, "B"),
        ]
    )
    assert lots.without_units == {2, 3}
    assert not lots.sold and not lots.held


def test_an_unknown_cost_or_date_stays_unknown():
    lots = match_lots(
        [
            buy(date(2025, 3, 31), 10, None, is_opening=True),
            buy(date(2025, 6, 2), 10, 100),
            sell(date(2025, 7, 1), 15, 300, 2),
        ]
    )
    assert gains(lots) == [None, 50]
    assert [lot.bought_on for lot in lots.sold] == [None, date(2025, 6, 2)]


def test_a_demerger_moves_cost_and_keeps_the_dates():
    first, second = date(2024, 10, 1), date(2024, 12, 2)
    lots = match_lots(
        [
            buy(first, 1, "10"),
            buy(second, 2, "20.01"),
            Demerger(
                1, date(2026, 5, 1), ((2, D(3), D("7")), (3, D(6), D("9")))
            ),
            sell(date(2026, 7, 1), 3, 50, 5, asset=2),
        ]
    )
    assert [lot.bought_on for lot in lots.sold] == [first, second]
    assert sum(lot.cost for lot in lots.sold) == 7
    assert sum(lot.cost for lot in lots.held) == D("14.01") + 9
    assert sum(lot.cost for lot in lots.held if lot.asset_id == 1) == D(
        "14.01"
    )


def test_financial_years_change_on_the_first_of_april():
    assert financial_year(date(2026, 3, 31)) == "FY2025-26"
    assert financial_year(date(2026, 4, 1)) == "FY2026-27"
    assert financial_year(date(2100, 1, 1)) == "FY2099-00"


# What is known about one purchase or sale


def event(number, on, units, bank=None, table=CDSL, name=FUND, **more):
    return Event(
        number,
        {FUND: 1, OTHER: 2, SHARE: 3, CHILD: 4}.get(name, 9),
        name,
        (table, more.pop("key", str(number))),
        on,
        D(units),
        *(
            None if more.get(field) is None else D(more[field])
            for field in ("amount", "charges")
        ),
        None if bank is None else D(bank),
    )


def typed(number, on, units, price, money, name=FUND, **more):
    return Typed(
        number,
        name,
        more.pop("account", "A"),
        on,
        D(units),
        D(price) if price else None,
        D(money),
        **more,
    )


@pytest.mark.parametrize(
    ("money", "duty"),
    [
        ("2000", "0.10"),
        ("7500", "0.37"),
        ("50000", "2.50"),
        ("1591", "0.08"),
    ],
)
def test_stamp_duty(money, duty):
    assert stamp_duty(D(money)) == D(duty)


def test_the_price_proves_the_day():
    prices = {
        date(2026, 1, 5): D("10.0000"),
        date(2026, 1, 6): D("10.1000"),
        date(2026, 1, 7): D("10.2000"),
    }
    # (1000 - 0.05) / 10.1 = 99.005
    fact = fund_fact(
        event(1, date(2026, 1, 8), "99.005", "1000"),
        None,
        date(2026, 1, 8),
        prices,
    )
    assert (fact.trade_date, fact.price) == (date(2026, 1, 6), D("10.1"))
    assert (fact.date_proof, fact.money_proof, fact.units_proof) == (
        "official price",
        "bank",
        "cdsl",
    )
    assert (fact.stamp_duty, fact.unexplained) == (D("0.05"), 0)
    assert fact.reason_code is None


def test_a_sale_is_compared_after_its_tax():
    """Without the tax, a day with a lower price would look better."""
    prices = {
        date(2026, 1, 5): D("99.9990"),
        date(2026, 1, 6): D("100.0000"),
    }
    fact = fund_fact(
        event(1, date(2026, 1, 8), "-10000", "999990", REPORT),
        None,
        None,
        {date(2026, 1, 6): prices[date(2026, 1, 6)]},
    )
    assert (fact.securities_tax, fact.exit_load) == (D("10.00"), 0)
    assert fact.trade_date == date(2026, 1, 6)
    # Two days fit, so neither is proven.
    fact = fund_fact(
        event(1, date(2026, 1, 8), "-10000", "999990", REPORT),
        None,
        None,
        prices,
    )
    assert (fact.trade_date, fact.reason_code) == (
        date(2026, 1, 8),
        "date_not_exact",
    )


def test_a_typed_exit_load_is_apart_from_the_tax():
    day = date(2026, 1, 6)
    fact = fund_fact(
        event(1, day, "-1000", "98999", REPORT),
        typed(
            1,
            day,
            "-1000",
            "100",
            "98999",
            securities_tax=D("1"),
            other_fees=D("1000"),
        ),
        None,
        {day: D(100)},
    )
    assert (fact.securities_tax, fact.exit_load) == (1, 1000)
    assert fact.reason_code is None


def test_a_fee_that_nobody_knows_is_a_finding():
    day = date(2026, 1, 6)
    fact = fund_fact(
        event(1, day, "-1000", "98999", REPORT),
        typed(1, day, "-1000", "100", "98999", securities_tax=D("1")),
        None,
        {day: D(100)},
    )
    assert (fact.unexplained, fact.reason_code) == (1000, "fee_unexplained")


def test_sources_that_differ_are_a_finding():
    day = date(2026, 1, 6)
    row = typed(1, day, "10", "100", "1000.05")
    fact = fund_fact(event(1, day, "10", "1000"), row, day, {})
    assert (fact.money, fact.reason_code) == (1000, "money_differs")
    fact = fund_fact(event(1, day, "10"), None, day, {})
    assert (fact.money, fact.reason_code) == (None, "money_missing")


def test_a_typed_day_after_cdsl_is_not_believed():
    day = date(2026, 1, 6)
    fact = fund_fact(
        event(1, day, "10", "1000"),
        typed(1, day + timedelta(1), "10", "100", "1000"),
        day,
        {day + timedelta(1): D(100)},
    )
    assert (fact.trade_date, fact.date_proof) == (day, "cdsl")


def test_one_order_can_be_two_entries_and_the_other_way_round():
    day = date(2026, 1, 6)
    events = [
        event(1, day, "9"),
        event(2, day, "19"),
        event(3, day, "30"),
        event(4, day, "5"),
    ]
    rows = [
        typed(1, day, "28", "100", "2800", stamp_duty=D("0.15")),
        typed(2, day, "10", "100", "1000"),
        typed(3, day, "20", "100", "2000"),
        typed(4, day, "5", "100", "500", name=OTHER),
    ]
    found, left = pair_typed(events, rows)
    # Each part is a whole rupee amount again.
    assert [found[number].money for number in (1, 2, 3)] == [900, 1900, 3000]
    assert found[1].stamp_duty + found[2].stamp_duty == D("0.15")
    assert [row.transaction_id for row in left] == [4]


# Everything together


def demat(kind, on, account="1", isin=FUND, **more):
    return {
        "statement_uuid": "s1",
        "account": account,
        "kind": kind,
        "isin": isin,
        "as_of": str(on),
        "units": None,
        "credit": None,
        "debit": None,
        "valuation": None,
        "reason": None,
    } | more


def sources(**more):
    return Sources(
        **{
            "events": [],
            "openings": [],
            "typed": [],
            "earlier": [],
            "demat": [],
            "trades": [],
            "charges": [],
            "broker_cash": [],
            "changes": [],
            "prices": {},
            "accounts": {"1": "A", "2": "B", "broker:zerodha": "B"},
        }
        | more
    )


def fund_sources(**more):
    """Bought before and after the start, moved, and partly sold."""
    received = {"credit": "50", "statement_uuid": "s2"}
    moved = {"reason": "OF-CR"}
    return sources(
        **{
            "events": [
                event(1, date(2025, 6, 3), "50", "600"),
                event(2, date(2026, 1, 7), "-120", "1800", REPORT),
            ],
            "openings": [
                event(9, date(2025, 4, 1), "100", table="ledger.assets")
            ],
            "typed": [
                typed(1, date(2024, 9, 2), "100", "10", "1000"),
                typed(2, date(2025, 6, 2), "50", "12", "600"),
                typed(3, date(2026, 1, 6), "-120", "15", "1800", account="B"),
            ],
            "demat": [
                demat("holding", "2025-03-31", units="100"),
                demat("movement", "2025-06-03", credit="50"),
                # The next statement prints it again.
                demat("movement", "2025-06-03", **received),
                demat("movement", "2025-10-15", debit="150", reason="OF-DR"),
                demat("movement", "2025-10-15", "2", credit="150", **moved),
                demat("holding", "2026-01-31", "2", units="30"),
            ],
        }
        | more
    )


def test_a_sale_after_a_move():
    result = calculate(fund_sources())
    assert result.findings == []
    sold = [lot for lot in result.lots if lot.sold_entry_id == 2]
    assert [(lot.bought_source, lot.bought_entry_id) for lot in sold] == [
        (("investment_transactions", "1"), None),
        (None, 1),
    ]
    assert sum(lot.received - lot.cost for lot in sold) == 1800 - 1240
    (held,) = [lot for lot in result.lots if lot.sold_entry_id is None]
    assert (held.account, held.units, held.cost) == ("B", 30, 360)
    assert [fact.account for fact in result.facts] == ["A", "B"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        # An earlier purchase is missing.
        ({"typed": []}, "cost_missing"),
        (
            {"typed": [typed(1, date(2024, 9, 2), "90", "10", "900")]},
            "lots_differ",
        ),
        # CDSL prints other units.
        (
            {
                "demat": fund_sources().demat[:-1]
                + [demat("holding", "2026-01-31", "2", units="31")]
            },
            "units_differ",
        ),
        # Only one side of the move is printed.
        ({"demat": fund_sources().demat[:4]}, "units_missing"),
        ({"accounts": {"1": "A"}}, "units_missing"),
    ],
)
def test_says_why_a_gain_is_not_proven(change, code):
    result = calculate(fund_sources(**change))
    assert result.facts[1].reason_code == code


def test_a_typed_trade_without_an_entry_is_a_finding():
    rows = [*fund_sources().typed, typed(4, date(2026, 5, 4), "1", "9", "9")]
    result = calculate(fund_sources(typed=rows))
    assert result.findings == [(FUND, "entry_missing")]


def folio(cost, on="2026-01-31"):
    return {
        "account": "1",
        "isin": FUND,
        "as_of": on,
        "valuation": "450.00",
        "raw_cells": ["Fund", FUND, "30", "15.00", cost, "4,50.00", "0"],
    }


def test_the_cost_of_a_folio_equals_what_cdsl_prints():
    """An average cost hides which units were sold first."""
    exact = [
        typed(1, date(2025, 3, 31), "70", None, "500", is_opening=True),
        typed(2, date(2025, 3, 31), "30", None, "500", is_opening=True),
    ]
    average = [
        typed(1, date(2025, 3, 31), "100", None, "1000", is_opening=True)
    ]
    for rows, reason in ((exact, None), (average, "printed_cost_differs")):
        result = calculate(
            sources(
                events=[event(2, date(2026, 1, 7), "-70", "910")],
                openings=[event(9, date(2025, 4, 1), "100")],
                typed=[*rows, typed(3, date(2026, 1, 7), "-70", "13", "910")],
                folios=[folio("500.00"), folio("1,000.00", "2025-04-30")],
            )
        )
        assert result.facts[0].reason_code == reason


def test_a_cost_that_cannot_be_read_stops_everything():
    assert printed_cost(folio("1,23,456.78")) == D("123456.78")
    for wrong in ("", "about 5", "500"):
        with pytest.raises(LedgerError, match="folio_cost_unreadable"):
            printed_cost(folio(wrong))


def share_sources(**more):
    """Bought before the start, split, and sold with a contract note."""
    note = {"statement_uuid": "n1", "segment": "NCL-Cash"}
    return sources(
        **{
            "events": [
                event(
                    1,
                    date(2026, 7, 8),
                    "-10",
                    table="trade_source_tracker",
                    name=CHILD,
                    key=f"2026-07-08/{CHILD}/S",
                    amount="1000",
                    charges="1.35",
                )
            ],
            "openings": [
                event(8, date(2025, 4, 1), "10", name=SHARE, amount="900")
            ],
            "typed": [
                typed(
                    1,
                    date(2024, 9, 2),
                    "10",
                    "90",
                    "900",
                    name=SHARE,
                    account="B",
                )
            ],
            "trades": [
                {
                    "statement_uuid": "n1",
                    "trade_date": "2026-07-08",
                    "isin": CHILD,
                    "side": "S",
                    "quantity": "10",
                    "net_value": "1000",
                }
            ],
            "charges": [
                note
                | {"component": "Securities transaction tax", "amount": "-1"},
                note | {"component": "Exchange charges", "amount": "-0.35"},
            ],
            "broker_cash": [
                {
                    "description": "DP Charges for Sale of X on 08/07/2026",
                    "amount": "15.34",
                }
            ],
            "changes": [
                {
                    "kind": "demerger",
                    "change_date": "2026-05-01",
                    "isin": isin,
                    "units": units,
                    "cost": cost,
                }
                for isin, units, cost in (
                    (SHARE, "0", "-300"),
                    (CHILD, "10", "300"),
                )
            ],
        }
        | more
    )


def test_a_share_sale_after_a_demerger():
    result = calculate(share_sources())
    (fact,) = result.facts
    assert fact.money == 1000 - D("1.35") - D("15.34")
    assert (fact.securities_tax, fact.other_fees) == (1, D("15.69"))
    assert (fact.account, fact.reason_code) == ("B", None)
    (sold,) = [lot for lot in result.lots if lot.sold_on]
    assert (sold.cost, sold.bought_on) == (300, date(2024, 9, 2))


def test_a_demat_fee_that_is_not_there_yet():
    result = calculate(share_sources(broker_cash=[]))
    assert result.facts[0].reason_code == "demat_fee_missing"


def test_a_demerger_must_add_up():
    wrong = [dict(row) for row in share_sources().changes]
    wrong[0]["cost"] = "-299"
    result = calculate(share_sources(changes=wrong))
    assert (CHILD, "demerger_differs") in result.findings
    assert result.facts[0].reason_code == "units_missing"


def test_the_two_sides_of_a_switch_prove_each_other():
    day = date(2025, 8, 12)
    result = calculate(
        fund_sources(
            events=[
                event(1, day, "-100"),
                event(2, day + timedelta(1), "50", name=OTHER),
            ],
            typed=[
                typed(1, date(2024, 9, 2), "100", "10", "1000"),
                typed(2, day, "-100", "12", "1200"),
                typed(3, day, "50", "24", "1200", name=OTHER),
            ],
            demat=[],
        )
    )
    assert [fact.money_proof for fact in result.facts] == ["switch"] * 2


def test_bonds_and_us_shares_use_their_own_tables():
    def earlier(name, amount):
        return Entry(
            asset=name,
            source=("made_up", name),
            entry_date=date(2024, 10, 1),
            kind="buy",
            units=D(2),
            amount=D(amount),
            charges=D(1),
        )

    result = calculate(
        sources(
            events=[
                event(1, date(2026, 3, 2), "-2", "2000", name="bond:X"),
                Event(
                    2,
                    8,
                    "us:Y",
                    ("us_transactions", "1"),
                    date(2026, 4, 2),
                    D(-2),
                    D(30),
                    None,
                    None,
                ),
            ],
            openings=[
                event(8, date(2025, 4, 1), "2", name="bond:X"),
                Event(
                    9,
                    8,
                    "us:Y",
                    None,
                    date(2025, 4, 1),
                    D(2),
                    D(20),
                    None,
                    None,
                ),
            ],
            earlier=[earlier("bond:X", 2010), earlier("us:Y", 20)],
            accounts={"us": "US"},
        )
    )
    assert [lot.received - lot.cost for lot in result.lots] == [-11, 9]
    assert [fact.reason_code for fact in result.facts] == [None, None]
    text = "\n".join(calculate_gains.describe(result))
    assert "FY2025-26  Bonds" in text and "gain -11.000" in text
    assert "FY2026-27  US, in dollars" in text and "gain 9.000" in text


def test_a_sale_without_a_gain_is_counted():
    text = "\n".join(
        calculate_gains.describe(calculate(fund_sources(typed=[])))
    )
    assert "gain 0.000  without a gain: 1" in text
    assert "cost_missing" in text


def run(arguments, **results):
    store, database = MagicMock(**results), MagicMock()
    store.sources.return_value = fund_sources()
    database.transaction.return_value = nullcontext()
    database.rehearsal.return_value = nullcontext()
    with (
        patch.object(calculate_gains, "AuroraClient"),
        patch.object(calculate_gains, "Database", return_value=database),
        patch.object(calculate_gains, "GainStore", return_value=store),
    ):
        return calculate_gains.main(arguments), store, database


def test_the_command_saves_only_when_it_is_told_to(capsys):
    code, _, database = run([])
    assert code == 0 and not database.transaction.called
    assert "Nothing was saved" in capsys.readouterr().out
    code, _, database = run(["--save"], **{"save.return_value": 7})
    assert code == 0 and not database.rehearsal.called
    assert "Saved as calculation 7" in capsys.readouterr().out
    run(["--save"], **{"save.return_value": None})
    assert "the same as the last one" in capsys.readouterr().out


def test_the_command_waits_for_the_ledger(capsys):
    error = LedgerError("ledger_run_not_completed")
    code, store, _ = run(["--save"], **{"last_run.side_effect": error})
    assert code == 1 and not store.save.called
    assert "Nothing was saved" in capsys.readouterr().out
