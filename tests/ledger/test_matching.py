from datetime import timedelta
from unittest import TestCase

from ledger.matching.alerts import match_alerts
from ledger.matching.pairs import unique_pairs
from ledger.matching.transfers import match_transfers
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


class TransferTests(TestCase):
    def test_cards_come_before_banks(self):
        paid = transaction()
        card = transaction(
            direction="credit", statement_type="credit_card", day=later(2)
        )
        bank = transaction(direction="credit", institution_code="bank_b")
        (pair,) = match_transfers([paid, card, bank])
        self.assertEqual((pair.paid, pair.received), (paid, card))
        self.assertEqual(pair.days, 2)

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
