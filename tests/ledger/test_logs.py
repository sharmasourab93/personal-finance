"""The logs must appear in Lambda, and must hold nothing private."""

import importlib
import json
import logging
import pkgutil
from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

import ledger
from ledger.categories.book import CategoryBook
from ledger.categories.rules import Rulebook
from ledger.errors import LedgerError
from ledger.matching.alerts import match_alerts
from ledger.models import Evidence, Rule
from ledger.storage.database import Database


def events(captured):
    return [json.loads(record.getMessage()) for record in captured.records]


class LogTests(TestCase):
    def test_every_module_logs_below_the_level_of_lambda(self):
        for module in pkgutil.walk_packages(ledger.__path__, "ledger."):
            logger = logging.getLogger(
                importlib.import_module(module.name).__name__
            )
            self.assertTrue(logger.isEnabledFor(logging.DEBUG), module.name)

    def test_a_statement_is_named_without_its_values(self):
        client = Mock()
        client.execute_statement.return_value = {"numberOfRecordsUpdated": 2}
        with self.assertLogs("ledger", "DEBUG") as logs:
            Database(client).change(
                "UPDATE ledger.runs SET a = :a", a="private-marker"
            )
        (event,) = events(logs)
        self.assertEqual(event["statement"], "update ledger.runs")
        self.assertEqual(event["rows"], 2)
        self.assertNotIn("private-marker", str(logs.output))

    def test_a_failed_statement_is_named(self):
        client = Mock()
        client.execute_statement.side_effect = ValueError("private-marker")
        with (
            self.assertLogs("ledger", "WARNING") as logs,
            self.assertRaises(ValueError),
        ):
            Database(client).rows("SELECT 1 FROM source.source_tracker AS s")
        (event,) = events(logs)
        self.assertEqual(event["event"], "statement_failed")
        self.assertEqual(event["statement"], "read source.source_tracker")
        self.assertNotIn("private-marker", str(logs.output))

    def test_a_wrong_rule_is_logged_by_its_number(self):
        with (
            self.assertLogs("ledger", "ERROR") as logs,
            self.assertRaises(LedgerError),
        ):
            Rulebook([Rule(7, "(private-marker")], CategoryBook([]))
        (event,) = events(logs)
        self.assertEqual(event["rule_id"], 7)
        self.assertNotIn("private-marker", str(logs.output))

    def test_the_log_says_why_alerts_have_no_pair(self):
        def record(key, amount):
            return Evidence(
                key,
                "bank",
                date(2025, 5, 1),
                "debit",
                Decimal(amount),
                "INR",
                "private-marker",
            )

        with self.assertLogs("ledger", "INFO") as logs:
            match_alerts(
                [record("a", 1), record("b", 2), record("c", 3)],
                [record("d", 1), record("e", 2), record("f", 2)],
            )
        (event,) = events(logs)
        self.assertEqual(
            event,
            {
                "event": "alerts_compared",
                "alerts": 3,
                "repeated": 0,
                "paired": 2,
                "evidence": {"same_name": 1},
                "equal_payments": 1,
                "without_candidate": 1,
            },
        )
        self.assertNotIn("private-marker", str(logs.output))
