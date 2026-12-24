"""Traceability, revision safety, and statement-level duplicate decisions."""

import json
from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from book_keeper.book_keeper import BookKeeper, MessageProcessingError
from book_keeper.database_writer import AuroraWriter
from book_keeper.database_writer.aurora_writer import StatementPersistenceError
from book_keeper.database_writer.serialization import statement_fingerprint
from book_keeper.ingestion_models import MessageReceipt, StatementClaim
from book_keeper.statement_readers.readers.credit_cards.federal_credit_card_reader import (
    FederalCreditCardReader,
)
from tests.statement_readers.test_book_keeper_ingestion import document
from tests.statement_readers.test_statement_readers import SCAPIA, context_for


def response(value):
    return {"records": [[{"stringValue": value}]]}


def parameters(call):
    return {
        item["name"]: next(iter(item["value"].values()))
        for item in call.kwargs["parameters"]
    }


class StatementIdentityTests(TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.transaction.side_effect = lambda: nullcontext("tx")
        self.writer = AuroraWriter(self.client)
        self.reader = Mock()
        result = FederalCreditCardReader().read(context_for(SCAPIA))
        self.result = replace(result, pdf_sha256="a" * 64)
        self.reader.extract_statement.return_value = self.result
        self.keeper = BookKeeper(self.writer, self.reader)
        self.receipt = MessageReceipt("queue", "id", 1)
        self.updated = {"numberOfRecordsUpdated": 1}

    def test_duplicate_and_original_in_one_message(self):
        body = {
            "Records": [
                document("one/File+Name.pdf"),
                document("two/other%2Bname.pdf"),
            ]
        }
        self.client.execute_statement.side_effect = [
            response("IN_PROGRESS"),
            self.updated,
            response("copy"),
            response("DUPLICATE"),
            response("new"),
            response("INSERT"),
            {"numberOfRecordsUpdated": 2},
            self.updated,
            self.updated,
        ]
        count = self.keeper.process_message(self.receipt, json.dumps(body))
        self.assertEqual(count, 1)
        calls = self.client.execute_statement.call_args_list
        self.assertEqual(json.loads(parameters(calls[0])["body"]), body)
        self.assertNotIn("queue_arn", parameters(calls[0]))
        links = json.loads(parameters(calls[1])["revisions"])
        self.assertEqual(
            [x["s3_key"] for x in links],
            ["one/File Name.pdf", "two/other+name.pdf"],
        )
        self.assertEqual(links[0]["s3_version_id"], "v1")
        self.assertEqual(links[0]["s3_bucket"], "synthetic-bucket")
        self.assertEqual(parameters(calls[3])["pdf"], "a" * 64)
        self.assertEqual(
            parameters(calls[3])["fingerprint"],
            statement_fingerprint(self.result.transactions),
        )
        self.assertEqual(
            sum(
                "INSERT INTO source.source_tracker" in c.args[0] for c in calls
            ),
            1,
        )
        self.assertEqual(parameters(calls[-1])["status"], "COMPLETED")

    def test_redriven_copy_skips_reader_and_acknowledges(self):
        self.client.execute_statement.side_effect = [
            response("IN_PROGRESS"),
            self.updated,
            {"records": []},
            {"records": [[{"longValue": 1}]]},
            self.updated,
        ]
        self.assertEqual(
            self.keeper.process_message(
                self.receipt, json.dumps({"Records": [document()]})
            ),
            0,
        )
        self.reader.extract_statement.assert_not_called()
        calls = self.client.execute_statement.call_args_list
        self.assertIn("DUPLICATE", calls[2].args[0])
        self.assertIn("DUPLICATE", calls[3].args[0])
        self.assertEqual(parameters(calls[-1])["status"], "COMPLETED")

    def test_changed_revision_is_flagged_without_replacing_original(self):
        self.client.execute_statement.side_effect = [
            response("IN_PROGRESS"),
            self.updated,
            response("changed"),
            response("CONFLICT"),
            self.updated,
            self.updated,
        ]
        with self.assertRaises(MessageProcessingError) as caught:
            self.keeper.process_message(
                self.receipt, json.dumps({"Records": [document(version="v2")]})
            )
        self.assertEqual(caught.exception.code, "statement_revision_conflict")
        self.assertEqual(caught.exception.status, "FAILED")
        calls = self.client.execute_statement.call_args_list
        self.assertEqual(parameters(calls[-2])["statement_uuid"], "changed")
        self.assertEqual(
            parameters(calls[-1])["error_code"], "statement_revision_conflict"
        )
        self.assertFalse(
            any(
                "INSERT INTO source.source_tracker" in c.args[0] for c in calls
            )
        )

    def test_lost_or_unknown_decision_cannot_insert(self):
        for value in ("LOST", "unexpected"):
            self.client.execute_statement.reset_mock()
            self.client.execute_statement.return_value = response(value)
            with self.assertRaises(StatementPersistenceError):
                self.writer.save_statement(
                    StatementClaim("id", "token"), self.result
                )
            self.client.execute_statement.assert_called_once()

    def test_invalid_notification_still_records_receipt(self):
        self.client.execute_statement.return_value = response("IN_PROGRESS")
        self.writer.receive_message(self.receipt, "not-json")
        body = parameters(self.client.execute_statement.call_args)["body"]
        self.assertEqual(json.loads(body), "not-json")

    def test_statement_digest_ignores_path_but_preserves_order_and_repeats(
        self,
    ):
        a, b = self.result.transactions
        fingerprint = statement_fingerprint([a, b])
        self.assertEqual(
            fingerprint,
            statement_fingerprint([replace(a, source_uri="other"), b]),
        )
        for rows in (
            [b, a],
            [a, a, b],
            [replace(a, metadata={"balance": "9.00"}), b],
            [replace(a, reward_points=2), b],
        ):
            self.assertNotEqual(fingerprint, statement_fingerprint(rows))
        self.assertIsNone(statement_fingerprint([]))
