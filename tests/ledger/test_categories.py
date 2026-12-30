from decimal import Decimal
from unittest import TestCase

from ledger.categories.likely import likely_decision
from ledger.categories.rules import Ask, Rulebook
from ledger.errors import LedgerError
from ledger.models import Rule
from tests.ledger.ledger_samples import book, transaction

RATION, MILK, NOT_SURE, AUTOMATIC, INTEREST = 1, 2, 3, 4, 5
MONEY_IN, MONEY_OUT, REFUND, CARD_PAYMENT = 6, 7, 8, 9


class RuleTests(TestCase):
    def decide(self, *rules, **values):
        return Rulebook(rules, book()).decide(
            transaction(**{"description": "Exam ple-SHOP 12", **values})
        )

    def test_letters_decide(self):
        found = self.decide(Rule(7, "EXAMPLESHOP", category_id=RATION))
        self.assertEqual(
            (found.category_id, found.status, found.rule_id),
            (RATION, "confirmed", 7),
        )
        self.assertIsNone(self.decide(Rule(7, "OTHER", category_id=RATION)))

    def test_limits_of_a_rule(self):
        for limit, fits in (
            ({"statement_type": "credit_card"}, False),
            ({"statement_type": "bank_account"}, True),
            ({"direction": "credit"}, False),
            ({"min_amount": Decimal(101)}, False),
            ({"min_amount": Decimal(100), "max_amount": Decimal(100)}, True),
            ({"max_amount": Decimal(99)}, False),
        ):
            with self.subTest(limit):
                found = self.decide(
                    Rule(1, "SHOP", category_id=RATION, **limit)
                )
                self.assertEqual(found is not None, fits)

    def test_the_direction_must_fit(self):
        rule = Rule(1, "SHOP", category_id=RATION)
        self.assertIsNone(self.decide(rule, direction="credit"))
        income = Rule(1, "SHOP", category_id=INTEREST)
        self.assertIsNone(self.decide(income))
        self.assertIsNotNone(self.decide(income, direction="credit"))

    def test_priority_and_disagreement(self):
        first = Rule(1, "EXAMPLE", priority=1, category_id=MILK)
        second = Rule(2, "SHOP", category_id=RATION)
        self.assertEqual(self.decide(second, first).category_id, MILK)
        equal = Rule(3, "EXAMPLE", category_id=MILK)
        self.assertIs(self.decide(second, equal), Ask.PERSON)
        mixed = Rule(4, "SHOP", category_id=None)
        self.assertIs(self.decide(mixed), Ask.PERSON)

    def test_a_missing_side_is_only_suggested(self):
        found = self.decide(Rule(1, "SHOP", category_id=CARD_PAYMENT))
        self.assertEqual(found.status, "suggested")

    def test_an_invalid_pattern_stops_the_stage(self):
        with self.assertRaisesRegex(LedgerError, "invalid_rule_pattern"):
            Rulebook([Rule(1, "SHOP(", category_id=RATION)], book())


class LikelyTypeTests(TestCase):
    def test_each_kind_of_row(self):
        card, credit = {"statement_type": "credit_card"}, {
            "direction": "credit"
        }
        for name, row, expected, status in (
            ("small", transaction("499.99"), AUTOMATIC, "suggested"),
            ("bank", transaction(500), NOT_SURE, "not_sure"),
            ("large bank", transaction(5000), MONEY_OUT, "not_sure"),
            ("large card", transaction(5000, **card), NOT_SURE, "not_sure"),
            ("bank credit", transaction(**credit), MONEY_IN, "not_sure"),
            (
                "card credit",
                transaction(**card, **credit),
                REFUND,
                "not_sure",
            ),
            (
                "foreign card",
                transaction(5, currency="USD", **card),
                NOT_SURE,
                "not_sure",
            ),
        ):
            with self.subTest(name):
                found = likely_decision(row, book())
                self.assertEqual(
                    (found.category_id, found.status), (expected, status)
                )

    def test_a_mixed_shop_is_never_automatic(self):
        found = likely_decision(transaction(10), book(), ask=True)
        self.assertEqual(
            (found.category_id, found.status), (NOT_SURE, "not_sure")
        )
