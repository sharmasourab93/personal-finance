"""Invented rows for each kind of asset, and the payments behind them."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from ledger.assets.abroad import read_share_plan, read_us_account
from ledger.assets.bonds import read_bonds
from ledger.assets.demat import Demat
from ledger.assets.entries import Entry, Payment, around, share_out
from ledger.assets.funds import plain_name, read_funds
from ledger.assets.metals import read_metals
from ledger.assets.retirement import read_nps, read_provident_funds
from ledger.assets.shares import BROKER, read_broker_cash, read_shares
from ledger.errors import LedgerError
from ledger.matching.payments import (
    group_bills,
    match_payments,
    share_payments,
)
from ledger.models import FIRST_DAY
from tests.ledger.ledger_samples import transaction

DAY = date(2025, 6, 10)
FUND, SHARE = "INF000A01011", "INE000A01011"


def rows(names, *values):
    names = names.split()
    return [dict(zip(names, value, strict=True)) for value in values]


def short(found):
    """The kind, units and amount of each entry."""
    return [(e.kind, e.units, e.amount) for e in found.entries]


def by_reason(found):
    return sorted((key, reason) for (_, key), reason in found.problems.items())


# Metals


def item(code, weight="10", purchase=None, invested=None, purity=22):
    return {
        "item_code": code,
        "metal": "gold",
        "purity": purity,
        "weight": weight,
        "purchase_id": purchase,
        "invested": invested,
    }


def bill(key, day=str(DAY), cost="1000", making="50", tax="30", **values):
    return {
        "purchase_id": key,
        "metal": "gold",
        "purchased_on": day,
        "metal_cost": cost,
        "stone_cost": None,
        "making_charges": making,
        "discount": None,
        "tax": tax,
        **values,
    }


def test_metal_items_of_every_age():
    found = read_metals(
        [
            item("INHERITED", purity=None),
            item("OLD", purchase=1, invested="700"),
            item("NO-DATE", purchase=2, invested="80"),
            item("A", "3", 3),
            item("B", "1", 3),
            item("UNWEIGHED", None),
        ],
        [
            bill(1, "2025-03-31"),
            bill(2, None),
            bill(3, stone_cost="20", discount="10"),
        ],
    )
    assert short(found) == [
        ("opening", 10, None),
        ("opening", 10, 700),
        ("opening", 10, 80),
        ("buy", 3, Decimal("757.50")),
        ("buy", 1, Decimal("252.50")),
    ]
    assert found.entries[0].asset == "metal:gold:unknown"
    assert [e.charges for e in found.entries[3:]] == [60, 20]
    assert found.bills[0].amount == 1090
    assert by_reason(found) == [("UNWEIGHED", "weight_missing")]


def test_a_bill_without_an_item_or_a_cost():
    found = read_metals([], [bill(1), bill(2, cost=None)])
    assert not found.entries
    assert by_reason(found) == [
        ("1", "item_missing"),
        ("2", "bill_incomplete"),
    ]
    # Its payment is still explained.
    assert [b.amount for b in found.bills] == [1080]


def bills(*values):
    found = read_metals(
        [item(str(n), purchase=n) for n, *_ in values],
        [
            bill(n, str(DAY + timedelta(days=days)), cost, None, None)
            for n, days, cost in values
        ],
    )
    return found.bills


def paid(amount, days=0):
    return transaction(amount, DAY + timedelta(days=days))


def test_payments_are_shared_by_two_bills():
    first, second = paid(700, -8), paid(500, 3)
    (group,) = group_bills(
        bills((1, 0, "600"), (2, 3, "600")), [first, second]
    )
    assert group.agrees
    assert [
        (link.transaction, link.entry.source[1], link.amount)
        for link in share_payments(group)
    ] == [(first, "1", 600), (first, "2", 100), (second, "2", 500)]


def test_one_wrong_bill_does_not_hide_its_neighbours():
    groups = group_bills(
        bills((1, 0, "600"), (2, 10, "900"), (3, 40, "50")),
        [paid(600), paid(800, 10), paid(50, 40)],
    )
    assert [(g.agrees, g.difference) for g in groups] == [
        (True, 0),
        (False, -100),
        (True, 0),
    ]


def test_a_payment_long_after_the_bill_is_apart():
    groups = group_bills(bills((1, 0, "600")), [paid(600, 22)])
    assert [(len(g.bills), len(g.rows)) for g in groups] == [(1, 0), (0, 1)]
    assert not groups[0].agrees


# Payments


def bought(key, amount, days=0, units=1, **values):
    day = DAY + timedelta(days=days)
    return Entry(
        "asset",
        ("orders", key),
        day,
        "buy" if units > 0 else "sell",
        Decimal(units),
        payment=Payment(
            Decimal(amount), *around(day, before=5, after=5), **values
        ),
    )


def links(entries, payments, rank=0, rejected=frozenset()):
    return sorted(
        (link.entry.source[1], link.transaction.amount, link.amount)
        for link in match_payments(
            entries, payments, lambda row, entry: rank, rejected
        )
    )


def test_a_payment_for_one_order_and_one_for_several():
    entries = [bought("a", 500), bought("b", 200), bought("c", 100, 2)]
    assert links(entries, [paid(300, 1), paid(500)]) == [
        ("a", 500, 500),
        ("b", 300, 200),
        ("c", 300, 100),
    ]


@pytest.mark.parametrize(
    ("entries", "payments"),
    [
        # Two equal payments for one order.
        ([bought("a", 500)], [paid(500), paid(500)]),
        # Two ways to reach the sum.
        ([bought("a", 1), bought("b", 2), bought("c", 2)], [paid(3)]),
        ([bought("a", 500)], [paid(500, 6)]),
        ([bought("a", 500, units=-1)], [paid(500)]),
        ([bought("a", 500)], [paid(501)]),
    ],
)
def test_no_link_when_there_is_a_doubt(entries, payments):
    assert links(entries, payments) == []


def test_the_bank_row_of_the_source_and_a_rejected_link():
    row = transaction(490, DAY + timedelta(days=30), source_record_id=7)
    entry = bought("a", 500, source_record_id=7)
    assert links([entry], [row]) == [("a", 490, 490)]
    pair = frozenset({(row.transaction_id, entry.key)})
    assert links([entry], [row], rejected=pair) == []


def test_only_the_text_can_say_that_interest_is_included():
    entry = bought("a", 1000, units=-1, interest=Decimal("0.05"))
    row = transaction(1040, DAY, direction="credit")
    assert links([entry], [row]) == [("a", 1040, 1000)]
    assert links([entry], [row], rank=2) == []


def test_shares_of_an_amount_add_up():
    parts = share_out(Decimal(100), [Decimal(1)] * 3)
    assert parts == [Decimal("33.33"), Decimal("33.33"), Decimal("33.34")]


# Funds


def cdsl(*values):
    """Holdings and movements that one or two statements print."""
    return rows(
        "statement_uuid account kind isin as_of units credit debit valuation"
        " reason",
        *values,
    )


def holding(day, units, account="1", isin=FUND, value="1"):
    return ("s", account, "holding", isin, day, units, None, None, value, None)


def movement(statement, day, credit, debit=None, reason="BSECH", account="1"):
    values = (None, credit, debit, None, reason)
    return (statement, account, "movement", FUND, day, *values)


def test_movements_are_counted_once():
    demat = Demat(
        cdsl(
            holding("2025-03-31", "5"),
            holding("2025-03-31", "2", "2"),
            holding("2025-06-30", "9"),
            holding("2025-06-30", None, "2", value="0.00"),
            # Two equal orders, printed by two statements.
            *[movement(s, "2025-05-02", "3") for s in ("s", "t") * 2],
            movement("s", "2025-05-09", None, "4"),
            # From one own account to the other.
            movement("s", "2025-05-20", None, "2", "OF-DR TD:1", "2"),
            movement("s", "2025-05-20", "2", None, "OF-CR TD:1"),
            movement("s", "2025-03-05", "7"),
        )
    )
    assert demat.at_start(FUND) == 7
    assert demat.now(FUND) == 9
    assert [(m.units, m.number) for m in demat.movements] == [
        (3, 1),
        (3, 2),
        (-4, 1),
    ]


def test_an_unknown_holding_stops_the_job():
    with pytest.raises(LedgerError, match="holding_without_units"):
        Demat(cdsl(holding("2025-06-30", None, value="5")))


def report(key, kind, day, units, amount, fund="Example Fund", **values):
    costs = {"stamp_duty": None, "exit_load": None, "stt": None} | values
    return {
        "source_key": key,
        "report_type": kind,
        "received_on": day,
        "fund": fund,
        "units": units,
        "amount": amount,
        **costs,
    }


def test_funds_use_the_report_and_then_only_the_units():
    demat = Demat(
        cdsl(
            holding("2025-03-31", "5"),
            holding("2025-06-30", "14"),
            movement("s", "2025-05-02", "3"),
            movement("s", "2025-05-08", "10"),
            movement("s", "2025-06-02", None, "4"),
        )
    )
    found = read_funds(
        [
            report("1", "allotment", "2025-05-09", "10", "99", stamp_duty="1"),
            report("2", "redemption", "2025-06-03", "4.001", "50", stt="1"),
            report("3", "allotment", "2025-06-04", "1", "9", "Another"),
        ],
        demat,
        {FUND: FUND, plain_name("b'EXAMPLE - FUND'"): FUND},
    )
    assert short(found) == [
        ("opening", 5, None),
        ("buy", 10, 99),
        ("sell", Decimal("-4.001"), 50),
        ("buy", 3, None),
    ]
    # Stamp duty is paid too. The amount of a sale is what arrives.
    assert [e.payment and e.payment.amount for e in found.entries] == [
        None,
        100,
        50,
        None,
    ]
    assert by_reason(found) == [("3", "asset_missing")]
    assert found.printed == {FUND: (date(2025, 6, 30), 14)}


# Provident funds and NPS


def fund_row(key, account, share, kind, day, amount, month=None, slip=None):
    return {
        "transaction_id": key,
        "account": account,
        "share": share,
        "kind": kind,
        "transaction_date": day,
        "salary_month": month,
        "amount": amount,
        "bank_record_id": None,
        "salary_statement_uuid": slip,
    }


def test_provident_funds_begin_with_one_opening():
    found = read_provident_funds(
        [
            fund_row(1, "ppf", "self", "opening", "2024-04-01", "100"),
            fund_row(2, "ppf", "self", "interest", "2025-03-31", "7"),
            fund_row(3, "ppf", "self", "deposit", "2025-04-02", "50"),
            fund_row(4, "epf", "employee", "deposit", "2025-04-30", "9", "m"),
            fund_row(
                5, "epf", "employee", "deposit", "2025-05-31", "9", "m", "s"
            ),
            fund_row(6, "epf", "employee", "withdrawal", "2025-06-30", "4"),
        ]
    )
    assert short(found) == [
        ("opening", 107, 107),
        ("deposit", 50, 50),
        ("deposit", 9, 9),
        ("withdrawal", -4, 4),
    ]
    assert [e.paid_from for e in found.entries] == [
        "nothing",
        "payment",
        "salary",
        "salary",
    ]
    assert by_reason(found) == [("4", "payslip_missing")]


def nps(kind, day, amount, units=None, scheme="E", text=None):
    return {
        "kind": kind,
        "tier": 1,
        "scheme": None if kind == "receipt" else scheme,
        "as_of": day,
        "description": text,
        "amount": amount,
        "units": units,
    }


def test_nps_waits_for_the_payslip():
    movements = [
        nps("allotment", "2025-05-12", "70", "7"),
        nps("allotment", "2025-05-12", "29", "2", "G"),
        nps("receipt", "2025-05-12", "99", text="For April, 2025"),
        nps("allotment", "2025-06-12", "99", "9"),
        nps("receipt", "2025-06-12", "99", text="For May, 2025"),
        nps("charge", "2025-07-01", "-1", "-0.1"),
        nps("switch_out", "2025-07-02", "-20", "-2"),
        nps("switch_in", "2025-07-02", "20", "2.5", "G"),
    ]
    holdings = rows(
        "tier scheme as_of units",
        (1, "E", "2025-03-31", "10"),
        (1, "A", "2025-03-31", "1"),
        (1, "E", "2025-07-31", "14.9"),
    )
    slips = rows("month amount", ("2025-04-01", "99.40"), ("2025-04-01", "5"))
    found = read_nps(movements, holdings, slips)
    assert short(found) == [
        ("opening", 10, None),
        ("opening", 1, None),
        ("charge", Decimal("-0.1"), 1),
        ("change", -2, -20),
        ("change", Decimal("2.5"), 20),
        ("buy", 7, 70),
        ("buy", 2, 29),
    ]
    # What did not reach NPS was a charge.
    assert found.entries[5].charges == Decimal("0.40")
    assert [reason for _, reason in by_reason(found)] == ["payslip_missing"]
    assert found.printed["nps:1:A"] == (date(2025, 7, 31), 0)


# Bonds


def bond(key, kind, day, units, amount, price=None, charges=None):
    return {
        "transaction_id": key,
        "bond_code": "X",
        "transaction_date": day,
        "kind": kind,
        "units": units,
        "price": price,
        "amount": amount,
        "charges": charges,
        "bank_record_id": None,
    }


def test_bonds_and_their_charges():
    found = read_bonds(
        rows("bond_code status", ("X", "closed")),
        [
            bond(1, "buy", "2025-01-01", "4", "400"),
            bond(2, "sell", "2025-02-01", "1", "130"),
            bond(3, "buy", "2025-05-01", "2", "205", "100", "5"),
            bond(4, "interest", "2025-05-02", None, "9"),
            bond(5, "repayment", "2025-05-03", None, "9"),
            bond(6, "repayment", "2025-06-01", "2", "200"),
        ],
    )
    # The sale takes its part of the cost with it.
    assert short(found) == [
        ("opening", 3, 300),
        ("buy", 2, 200),
        ("sell", -2, 200),
    ]
    assert found.entries[1].payment.amount == 205
    assert by_reason(found) == [
        ("5", "units_missing"),
        ("X", "repayment_missing"),
    ]


# Abroad


def us(key, kind, amount, units=None, symbol=None, name=None, **values):
    return {
        "source_key": key,
        "kind": kind,
        "transaction_date": "2025-05-01",
        "symbol": symbol,
        "name": name,
        "units": units,
        "amount": amount,
        "currency": "USD",
        "bank_record_id": None,
        "bank_amount": None,
        **values,
    }


def test_a_us_purchase_takes_cash_and_adds_units():
    found = read_us_account(
        [
            us("1", "deposit", "100", bank_amount="8500", bank_record_id=3),
            us("2", "buy", "60", "2", "AAA", "Example ETF"),
            us("3", "buy", "30", "1", None, "EXAMPLE etf"),
            us("4", "buy", "5", "1", None, "Unknown"),
            us("5", "tax", "1"),
            us("6", "deposit", "10"),
        ]
    )
    assert [(e.asset, *v) for e, v in zip(found.entries, short(found))] == [
        ("us:cash:USD", "deposit", 100, 100),
        ("us:AAA", "buy", 2, 60),
        ("us:AAA", "buy", 1, 30),
        ("us:cash:USD", "deposit", 10, 10),
        ("us:cash:USD", "withdrawal", -60, 60),
        ("us:cash:USD", "withdrawal", -30, 30),
        ("us:cash:USD", "charge", -1, 1),
    ]
    assert found.entries[0].exchange_rate == 85
    assert found.entries[0].payment.amount == 8500
    assert by_reason(found) == [
        ("4", "symbol_missing"),
        ("6", "payment_missing"),
    ]


def test_the_share_plan_waits_for_units():
    names = (
        "transaction_id symbol transaction_date salary_month kind share units"
        " amount exchange_rate salary_statement_uuid"
    )
    day, month = "2025-05-31", "2025-05-01"
    found = read_share_plan(
        rows(
            names,
            (1, "X", day, month, "buy", "employee", "0.5", "90", "85", "s"),
            (2, "X", day, month, "buy", "employer", None, None, None, "s"),
            (
                3,
                "X",
                day,
                month,
                "dividend",
                "employee",
                None,
                None,
                None,
                "s",
            ),
            (4, "X", day, month, "buy", "employer", "1", "9", None, None),
        )
    )
    assert short(found) == [("buy", Decimal("0.5"), 90)]
    assert found.entries[0].paid_from == "salary"
    assert by_reason(found) == [
        ("2", "units_missing"),
        ("4", "payslip_missing"),
    ]


# The broker


def test_the_trades_of_a_day_are_one_entry():
    trades = rows(
        "statement_uuid trade_date isin side quantity net_value",
        ("n", "2025-05-05", SHARE, "B", "3", "-300"),
        ("n", "2025-05-05", SHARE, "B", "1", "-100"),
        ("n", "2025-05-05", None, "B", "50", "-9999"),
        ("n", "2025-05-05", "INE000B01011", "S", "1", "100"),
        ("old", "2025-03-05", SHARE, "B", "3", "-300"),
    )
    charges = rows(
        "statement_uuid segment amount",
        ("n", "Equity", "-5"),
        ("n", "Futures and Options", "-70"),
    )
    changes = rows(
        "change_id kind change_date isin units cost",
        (1, "opening", "2025-04-01", SHARE, "10", "900"),
        (2, "demerger", "2025-05-01", SHARE, "0", "-200"),
    )
    found = read_shares(trades, charges, changes, Demat([]), {SHARE})
    assert short(found) == [
        ("opening", 10, 900),
        ("change", 0, -200),
        ("buy", 4, 400),
    ]
    assert found.entries[2].charges == 4
    assert [r for _, r in by_reason(found)] == ["asset_missing"]


def test_broker_cash_follows_the_printed_balance():
    names = (
        "source_record_id transaction_date direction amount description"
        " running_balance"
    )
    found = read_broker_cash(
        rows(
            names,
            (1, "2025-03-06", "debit", "20", "AMC for Demat", "-20"),
            (2, "2025-04-30", "credit", "100", "Funds added using UPI", "80"),
            (3, "2025-05-02", "debit", "10.004", "Net settlement", "70"),
            (4, "2025-05-09", "debit", "5", "DP Charges for Sale", "60"),
            (5, "2025-05-20", "debit", "60", "Funds auto-settled", "0"),
        )
    )
    assert [(e.kind, e.units, e.part_no) for e in found.entries] == [
        ("change", -20, 1),
        ("deposit", 100, 1),
        ("change", Decimal("-10.004"), 1),
        ("change", -5, 2),
        ("charge", -5, 1),
        ("withdrawal", -60, 1),
    ]
    assert found.entries[0].source == ("ledger.assets", BROKER)
    assert found.entries[0].entry_date == FIRST_DAY
    assert by_reason(found) == [("4", "statement_missing")]
