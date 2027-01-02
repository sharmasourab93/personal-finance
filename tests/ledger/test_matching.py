from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase

from ledger.matching.alerts import match_alerts
from ledger.matching.loan import FEE, INTEREST, PRINCIPAL, Instalment, parts_of
from ledger.matching.pairs import unique_pairs
from ledger.matching.refunds import match_refunds
from ledger.matching.salary import Payslip, match_salaries
from ledger.matching.transfers import match_transfers
from ledger.models import Category
from tests.ledger.ledger_samples import DAY, evidence, transaction


def later(days):
    return DAY + timedelta(days=days)


class PairTests(TestCase):
    def test_only_pairs_without_doubt_are_made(self):
        for name, candidates, expected in (
            ("one", {"a": [("x", 0)]}, {"a": "x"}),
            ("two rows", {"a": [("x", 0), ("y", 0)]}, {}),
            ("two alerts", {"a": [("x", 0)], "b": [("x", 0)]}, {}),
            ("best first", {"a": [("x", 0), ("y", 1)]}, {"a": "x"}),
            (
                "what is left becomes clear",
                {"a": [("x", 0)], "b": [("x", 1), ("y", 1)]},
                {"a": "x", "b": "y"},
            ),
            ("nothing", {"a": []}, {}),
        ):
            with self.subTest(name):
                pairs = unique_pairs(candidates)
                self.assertEqual(
                    {left: right for left, (right, _) in pairs.items()},
                    expected,
                )


class AlertTests(TestCase):
    def test_an_alert_finds_its_statement_row(self):
        for name, alert, rows, expected in (
            ("same day", evidence("a"), [evidence("r")], "r"),
            ("three days", evidence("a"), [evidence("r", day=later(3))], "r"),
            ("four days", evidence("a"), [evidence("r", day=later(4))], None),
            ("other amount", evidence("a"), [evidence("r", 99)], None),
            (
                "other account",
                evidence("a"),
                [evidence("r", institution_code="bank_b")],
                None,
            ),
            (
                "another account of the same bank",
                evidence("a", reference="1", account_id=1),
                [evidence("r", reference="1", account_id=2)],
                None,
            ),
            (
                "the account decides",
                evidence("a", account_id=1),
                [evidence("r", account_id=2), evidence("s", account_id=1)],
                "s",
            ),
            (
                "an unknown account",
                evidence("a"),
                [evidence("r", account_id=2)],
                "r",
            ),
            (
                "other direction",
                evidence("a"),
                [evidence("r", direction="credit")],
                None,
            ),
            (
                "the reference decides",
                evidence("a", reference="0042"),
                [evidence("r"), evidence("s", reference="42")],
                "s",
            ),
            (
                "another reference does not reject",
                evidence("a", reference="1"),
                [evidence("r", reference="2")],
                "r",
            ),
            (
                "the name decides",
                evidence("a", description="EXAMPLESH"),
                [
                    evidence("r"),
                    evidence("s", description="UPI-1-Example Shop"),
                ],
                "s",
            ),
            (
                "two on close days",
                evidence("a"),
                [evidence("r", day=later(1)), evidence("s", day=later(2))],
                None,
            ),
        ):
            with self.subTest(name):
                self.assertEqual(
                    match_alerts([alert], rows).get("a"), expected
                )

    def test_equal_payments_on_one_day(self):
        """Every row is used at most once, and none is lost."""
        a, b = evidence("a", reference="1"), evidence("b", reference="2")
        r, s = evidence("r"), evidence("s")
        shop = evidence("s", description="SECOND SHOP")
        for name, alerts, rows, expected in (
            ("two and two", [a, b], [r, s], {"a": "r", "b": "s"}),
            ("one alert", [a], [r, s], {"a": "r"}),
            ("one row", [a, b], [r], {"a": "r"}),
            (
                "two accounts",
                [evidence("a", account_id=1), evidence("b", account_id=1)],
                [
                    evidence("r", account_id=2),
                    evidence("s", account_id=1),
                    evidence("t", account_id=1),
                ],
                {"a": "s", "b": "t"},
            ),
            (
                "a known alert goes first",
                [evidence("a"), evidence("b", account_id=1)],
                [evidence("r", account_id=1), evidence("s", account_id=2)],
                {"a": "s", "b": "r"},
            ),
            (
                "a known row goes first",
                [evidence("a", account_id=1), evidence("b", account_id=2)],
                [evidence("r"), evidence("s", account_id=1)],
                {"a": "s", "b": "r"},
            ),
            (
                "a name goes first",
                [
                    a,
                    evidence("b", description="SECOND"),
                    evidence("c", description="SECOND"),
                ],
                [shop, evidence("t", description="SECOND SHOP"), r],
                {"a": "r", "b": "s", "c": "t"},
            ),
            (
                "another day waits for a person",
                [a, b],
                [r, evidence("s", day=later(1))],
                {"a": "r"},
            ),
        ):
            with self.subTest(name):
                self.assertEqual(match_alerts(alerts, rows), expected)

    def test_a_second_alert_for_one_payment_takes_no_other_row(self):
        rows = [evidence("r"), evidence("s")]
        alerts = [evidence(key, reference="7") for key in ("a", "b")]
        self.assertEqual(match_alerts(alerts, rows), {"a": "r"})
        # The one that the ledger already has stays the first.
        alerts[1] = evidence("b", reference="7", transaction_id=5)
        self.assertEqual(match_alerts(alerts, rows), {"b": "r"})
        # An earlier run has joined the first one.
        alone = evidence("b", reference="7", is_repeat=True)
        self.assertEqual(match_alerts([alone], rows), {})

    def test_equal_alerts_of_two_accounts_are_two_payments(self):
        """One reference can be on both, and every row is found."""
        rows = [evidence("r", account_id=1), evidence("s", account_id=2)]
        known = [
            evidence("b", reference="7", account_id=1),
            evidence("c", reference="7", account_id=2),
        ]
        expected = {"b": "r", "c": "s"}
        self.assertEqual(match_alerts(known, rows), expected)
        # An alert without an account repeats one of them, and hides neither.
        for saved in (None, 5):
            unclear = evidence("a", reference="7", transaction_id=saved)
            self.assertEqual(match_alerts([unclear, *known], rows), expected)
        again = evidence("d", reference="7", account_id=2)
        self.assertEqual(match_alerts([*known, again], rows), expected)


class TransferTests(TestCase):
    def test_cards_come_before_banks(self):
        paid = transaction()
        card = transaction(
            direction="credit", statement_type="credit_card", day=later(2)
        )
        bank = transaction(direction="credit", institution_code="bank_b")
        (pair,) = match_transfers([paid, card, bank])
        self.assertEqual((pair.paid, pair.received), (paid, card))
        self.assertEqual(pair.reason, "Same amount, 2 days apart")

    def test_two_accounts_of_one_bank(self):
        for paid, received, expected in (
            (1, 2, 1),
            (1, 1, 0),
            # The same bank and one unknown number can be one account.
            (1, None, 0),
        ):
            with self.subTest(paid=paid, received=received):
                pairs = match_transfers(
                    [
                        transaction(account_id=paid),
                        transaction(direction="credit", account_id=received),
                    ]
                )
                self.assertEqual(len(pairs), expected)

    def test_what_is_not_a_transfer(self):
        paid = transaction()
        for name, other in (
            ("same bank", transaction(direction="credit")),
            (
                "too late",
                transaction(
                    direction="credit",
                    institution_code="bank_b",
                    day=later(4),
                ),
            ),
            (
                "other amount",
                transaction(99, direction="credit", institution_code="bank_b"),
            ),
            ("both paid", transaction(institution_code="bank_b")),
        ):
            with self.subTest(name):
                self.assertEqual(match_transfers([paid, other]), [])

    def test_a_rejected_pair_stays_rejected(self):
        paid = transaction()
        other = transaction(direction="credit", institution_code="bank_b")
        rejected = frozenset({(paid.transaction_id, other.transaction_id)})
        self.assertEqual(len(match_transfers([paid, other])), 1)
        self.assertEqual(match_transfers([paid, other], rejected), [])

    def test_text_that_says_something_else(self):
        paid = transaction()
        other = transaction(direction="credit", institution_code="bank_b")
        for paid_says, other_says, count in (
            (None, None, 1),
            (None, False, 0),
            (False, None, 0),
            (True, False, 1),
            (False, False, 0),
        ):
            with self.subTest(paid=paid_says, other=other_says):
                says = {
                    row.transaction_id: value
                    for row, value in ((paid, paid_says), (other, other_says))
                    if value is not None
                }
                pairs = match_transfers([paid, other], text_says=says)
                self.assertEqual(len(pairs), count)

    def test_empty_amounts_are_never_paired(self):
        paid = transaction(0)
        other = transaction(0, direction="credit", institution_code="bank_b")
        self.assertEqual(match_transfers([paid, other]), [])

    def test_the_same_reference_comes_first(self):
        """Two equal transfers on one day are clear only by their numbers."""
        paid = [
            transaction(5000, description=text)
            for text in ("NEFT UTR NO: BANKA100000000001", "TO SELF")
        ]
        received = transaction(
            5000,
            day=later(1),
            direction="credit",
            institution_code="bank_b",
            description="NEFT-BANKA100000000001-SELF",
        )
        (pair,) = match_transfers([*paid, received])
        self.assertEqual((pair.paid, pair.received), (paid[0], received))
        self.assertEqual(pair.reason, "Same reference and amount")
        # The text says something else, but the number is the better evidence.
        says = {paid[0].transaction_id: False}
        self.assertEqual(
            len(match_transfers([*paid, received], text_says=says)), 1
        )

    def test_a_reference_does_not_replace_the_other_rules(self):
        text = "IMPS/100000001/SELF"
        paid = transaction(5000, description=text)
        for name, values in (
            ("other amount", {"amount": 4999}),
            ("too late", {"day": later(4)}),
            ("same account", {"institution_code": "bank_a"}),
        ):
            with self.subTest(name):
                credit = {
                    "amount": 5000,
                    "direction": "credit",
                    "institution_code": "bank_b",
                    "description": text,
                    **values,
                }
                received = transaction(**credit)
                self.assertEqual(match_transfers([paid, received]), [])


class RefundTests(TestCase):
    def test_a_refund_finds_its_purchase(self):
        food = Category(1, "expense", "Food", "Ration")
        family = Category(3, "expense", "Obligations", "Family support")
        fund = Category(2, "investment", "Funds", "Any")
        card = {"statement_type": "credit_card"}
        for name, purchase, credit, category, expected in (
            ("shop on a card", {**card}, {}, None, True),
            ("short name", {**card, "description": "EXAM"}, {}, None, True),
            (
                "only the city is the same",
                {**card, "description": "OTHER SHOP CITY"},
                {"description": "CITY METRO"},
                None,
                False,
            ),
            ("no name", {**card}, {"description": "ONLINE REFUND"}, None, 0),
            ("before", {**card, "day": later(1)}, {}, None, False),
            ("too late", {**card, "day": later(-181)}, {}, None, False),
            ("other amount", {**card, "amount": 99}, {}, None, False),
            ("other card", {**card, "institution_code": "b"}, {}, None, 0),
            ("a person in a bank", {}, {}, None, False),
            ("a known shop in a bank", {}, {}, food, True),
            ("an investment", {}, {}, fund, False),
            ("a relative", {}, {}, family, False),
        ):
            with self.subTest(name):
                bought = transaction(**purchase)
                back = transaction(direction="credit", **credit)
                found = match_refunds([back], [bought], lambda row: category)
                self.assertEqual(len(found), expected)

    def test_a_refund_belongs_to_the_card_of_its_purchase(self):
        card = {"statement_type": "credit_card"}
        bought = transaction(account_id=1, **card)
        for account_id, expected in ((1, 1), (2, 0), (None, 1)):
            with self.subTest(account_id=account_id):
                back = transaction(
                    direction="credit", account_id=account_id, **card
                )
                found = match_refunds([back], [bought], lambda row: None)
                self.assertEqual(len(found), expected)

    def test_the_closest_purchase_and_a_rejected_one(self):
        card = {"statement_type": "credit_card"}
        old = transaction(day=later(-9), **card)
        new = transaction(day=later(-2), **card)
        back = transaction(direction="credit", **card)

        def found(rejected=frozenset()):
            return [
                item.purchase
                for item in match_refunds(
                    [back], [old, new], lambda row: None, rejected
                )
            ]

        self.assertEqual(found(), [new])
        self.assertEqual(
            found(frozenset({(back.transaction_id, new.transaction_id)})),
            [old],
        )


class IncomeTests(TestCase):
    def test_a_payslip_finds_its_credit(self):
        slip = Payslip("a", date(2025, 6, 1), Decimal(100))
        for name, days, expected in (
            ("ten days early", [date(2025, 6, 20)], 1),
            ("ten days late", [date(2025, 7, 10)], 1),
            ("later", [date(2025, 7, 11)], 0),
            ("two equal", [date(2025, 6, 30)] * 2, 0),
        ):
            with self.subTest(name):
                rows = [transaction(day=day) for day in days]
                self.assertEqual(len(match_salaries([slip], rows)), expected)

    def test_the_parts_of_an_instalment(self):
        def loan(extra=0):
            return Instalment(
                "1",
                date(2025, 6, 1),
                *map(Decimal, (1000, 900, 100, extra)),
            )

        for name, item, paid, expected in (
            ("exact", loan(), 1000, [(PRINCIPAL, 900), (INTEREST, 100)]),
            (
                "a fee",
                loan(),
                1010,
                [(PRINCIPAL, 900), (INTEREST, 100), (FEE, 10)],
            ),
            ("too much", loan(), 1011, None),
            ("too little", loan(), 999, None),
            (
                "an extra repayment in another payment",
                loan(extra=500),
                1000,
                [(PRINCIPAL, 900), (INTEREST, 100)],
            ),
        ):
            with self.subTest(name):
                self.assertEqual(parts_of(item, Decimal(paid)), expected)
        whole = parts_of(loan(extra=500), Decimal(1505))
        self.assertEqual([amount for _, amount in whole], [900, 500, 100, 5])
