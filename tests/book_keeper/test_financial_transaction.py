"""Regression coverage for the canonical model and its JSON payload contract."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from unittest import TestCase

from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)


class FinancialTransactionTests(TestCase):
    """Keep exact internal values distinct from JSON-friendly payload types."""

    def setUp(self) -> None:
        self.transaction = FinancialTransaction(
            source_uri="synthetic.pdf",
            source_type="credit_card",
            institution="Test",
            institution_key="test_credit_card",
            transaction_date=date(2026, 9, 10),
            description="Synthetic purchase",
            amount=Decimal("1234.50"),
            currency="INR",
            direction="debit",
            signed_amount=Decimal("1234.50"),
            account_identifier="XXXX1234",
            posted_date=date(2026, 9, 11),
            reward_points=10,
            units=Decimal("2.500"),
            nav=Decimal("493.80"),
            metadata={"page_number": 1, "balance": "2000.00"},
        )

    def test_internal_types_and_payload_types(self) -> None:
        payload = self.transaction.to_dict()
        self.assertIs(type(self.transaction.transaction_date), date)
        self.assertIsInstance(self.transaction.amount, Decimal)
        self.assertIsInstance(self.transaction.signed_amount, Decimal)
        self.assertEqual(payload["transaction_date"], "2026-09-10")
        self.assertEqual(payload["posted_date"], "2026-09-11")
        self.assertIs(type(payload["amount"]), float)
        self.assertIs(type(payload["signed_amount"]), float)
        self.assertEqual(payload["amount"], 1234.5)
        self.assertEqual(payload["signed_amount"], 1234.5)
        self.assertEqual(self.transaction.amount, Decimal("1234.50"))

    def test_json_round_trip_preserves_date_string_and_numeric_amounts(
        self,
    ) -> None:
        transaction = replace(
            self.transaction,
            direction="credit",
            signed_amount=Decimal("-1234.50"),
        )
        decoded = json.loads(
            json.dumps(transaction.to_dict(), allow_nan=False)
        )
        self.assertEqual(decoded["transaction_date"], "2026-09-10")
        self.assertIs(type(decoded["amount"]), float)
        self.assertEqual(decoded["signed_amount"], -1234.5)

    def test_serialization_does_not_change_exact_arithmetic(self) -> None:
        transaction = replace(
            self.transaction,
            amount=Decimal("0.10"),
            signed_amount=Decimal("0.10"),
        )
        self.assertEqual(transaction.to_dict()["amount"], 0.1)
        self.assertEqual(transaction.amount + Decimal("0.20"), Decimal("0.30"))

    def test_other_fields_keep_existing_serialization(self) -> None:
        payload = self.transaction.to_dict()
        self.assertEqual(payload["account_identifier"], "XXXX1234")
        self.assertEqual(payload["units"], "2.500")
        self.assertEqual(payload["nav"], "493.80")
        self.assertEqual(payload["reward_points"], 10)
        self.assertEqual(payload["metadata"], self.transaction.metadata)
        self.assertIsNone(payload["category"])
        self.assertIsNone(
            replace(self.transaction, posted_date=None).to_dict()[
                "posted_date"
            ]
        )

    def test_transaction_date_requires_a_date_without_time(self) -> None:
        for value in ("2026-09-10", datetime(2026, 9, 10), None):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaisesRegex(
                    StatementValidationError, "must be a date"
                ):
                    replace(self.transaction, transaction_date=value)

    def test_amount_fields_require_finite_decimals(self) -> None:
        for field_name in ("amount", "signed_amount"):
            for value in (
                1.25,
                "1.25",
                1,
                Decimal("NaN"),
                Decimal("Infinity"),
            ):
                with self.subTest(
                    field=field_name, value_type=type(value).__name__
                ):
                    with self.assertRaisesRegex(
                        StatementValidationError, "finite Decimal"
                    ):
                        replace(self.transaction, **{field_name: value})

    def test_values_outside_float_range_cannot_emit_invalid_json(self) -> None:
        for field_name in ("amount", "signed_amount"):
            with self.subTest(field=field_name):
                transaction = replace(
                    self.transaction, **{field_name: Decimal("1e1000")}
                )
                with self.assertRaisesRegex(
                    StatementValidationError, "finite payload float"
                ):
                    transaction.to_dict()

    def test_zero_amounts_are_floats(self) -> None:
        transaction = replace(
            self.transaction,
            amount=Decimal("0.00"),
            signed_amount=Decimal("0.00"),
        )
        payload = transaction.to_dict()
        self.assertIs(type(payload["amount"]), float)
        self.assertEqual(payload["amount"], 0.0)
        self.assertIs(type(payload["signed_amount"]), float)
