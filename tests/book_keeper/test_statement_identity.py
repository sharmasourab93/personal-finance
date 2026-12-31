"""Traceability, revision safety, and statement-level duplicate decisions."""

import json
from dataclasses import replace
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

from book_keeper.book_keeper import BookKeeper, MessageProcessingError
from book_keeper.database_writer.aurora_writer import AuroraWriter
from book_keeper.database_writer.serialization import (
    result_fingerprint,
    statement_fingerprint,
)
from book_keeper.ingestion_models import MessageReceipt
from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.readers.credit_cards import (
    FederalCreditCardReader,
)
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)
from book_keeper.statement_readers.utils.document_identity import (
    document_key,
)
from tests.book_keeper.fake_database import FakeDatabase
from tests.book_keeper.samples import SCAPIA, context_for, document


class StatementIdentityTests(TestCase):
    def setUp(self):
        self.database = FakeDatabase()
        self.writer = AuroraWriter(self.database.connect())
        self.reader = Mock(spec=StatementExtractionService)
        result = FederalCreditCardReader().read(context_for(SCAPIA))
        self.result = replace(result, pdf_sha256="a" * 64)
        self.reader.extract_statement.return_value = self.result
        self.keeper = BookKeeper(self.writer, self.reader)

    def deliver(self, *documents, message_id="message", result=None):
        if result is not None:
            self.reader.extract_statement.return_value = result
        return self.keeper.process_message(
            MessageReceipt("queue", message_id, 1),
            json.dumps({"Records": list(documents)}),
        )

    def assert_rejected(self, code, *documents, **options):
        with self.assertRaises(MessageProcessingError) as caught:
            self.deliver(*documents, **options)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def changed_result(self, **changes):
        """The same statement with one amount and its PDF changed."""
        first, second = self.result.transactions
        rows = [replace(first, amount=Decimal("121.00")), second]
        return replace(
            self.result,
            **{"transactions": rows, "pdf_sha256": "b" * 64} | changes,
        )

    def test_logs_name_each_statement_and_its_outcome(self):
        def logged(*documents, message_id):
            with self.assertLogs("book_keeper", level="DEBUG") as logs:
                self.deliver(*documents, message_id=message_id)
            self.assertNotIn("private", str(logs.output))
            self.assertNotIn("synthetic-bucket", str(logs.output))
            entries = [json.loads(r.getMessage()) for r in logs.records]
            return [
                (entry["event"], entry.get("file"))
                for entry in entries
                if entry["event"] != "documents_processed"
            ]

        first = document("private/File+Name.pdf")
        name = "File Name.pdf"
        self.assertEqual(
            logged(first, message_id="one"),
            [
                ("statement_received", name),
                ("statement_extracted", name),
                ("statement_saved", name),
            ],
        )
        self.assertEqual(
            logged(first, message_id="two"),
            [
                ("statement_received", name),
                ("statement_already_processed", name),
            ],
        )
        self.assertEqual(
            logged(document("private/copy.pdf"), message_id="three"),
            [
                ("statement_received", "copy.pdf"),
                ("statement_extracted", "copy.pdf"),
                ("statement_duplicate", "copy.pdf"),
            ],
        )
        self.assertEqual(
            logged(first, message_id="one"),
            [("message_already_completed", None)],
        )

    def test_copy_in_one_message_is_linked_and_saves_no_rows(self):
        documents = [
            document("one/File+Name.pdf"),
            document("two/other%2Bname.pdf"),
        ]
        self.assertEqual(self.deliver(*documents), 1)

        original, copy = self.database.statements.values()
        self.assertEqual(original["status"], "COMPLETED")
        self.assertEqual(original["pdf"], "a" * 64)
        self.assertEqual(
            original["fingerprint"],
            statement_fingerprint(self.result.transactions),
        )
        self.assertEqual(copy["status"], "DUPLICATE")
        self.assertEqual(copy["duplicate_of"], "statement-1")
        self.assertEqual(
            [row["statement_uuid"] for row in self.database.rows],
            ["statement-1"] * 2,
        )

        message = self.database.messages["message"]
        self.assertEqual(message["status"], "COMPLETED")
        self.assertEqual(message["body"], {"Records": documents})
        self.assertEqual(
            message["revisions"],
            [
                {
                    "s3_bucket": "synthetic-bucket",
                    "s3_key": key,
                    "s3_version_id": "v1",
                }
                for key in ("one/File Name.pdf", "two/other+name.pdf")
            ],
        )

    def test_finished_files_are_not_read_again(self):
        documents = [document("one.pdf"), document("two.pdf")]
        self.deliver(*documents)
        saved = list(self.database.rows)
        self.reader.extract_statement.reset_mock()

        for message_id in ("message", "redriven"):
            with self.subTest(message=message_id):
                self.assertEqual(
                    self.deliver(*documents, message_id=message_id), 0
                )
                self.assertEqual(
                    self.database.messages[message_id]["status"], "COMPLETED"
                )
        self.reader.extract_statement.assert_not_called()
        self.assertEqual(self.database.rows, saved)
        self.assertEqual(self.database.statuses(), ["COMPLETED", "DUPLICATE"])

    def test_changed_revision_is_flagged_without_replacing_original(self):
        self.deliver(document())
        saved = list(self.database.rows)

        error = self.assert_rejected(
            "statement_revision_conflict",
            document(version="v2"),
            message_id="second",
            result=self.changed_result(),
        )
        self.assertEqual(error.status, "FAILED")
        original, changed = self.database.statements.values()
        self.assertEqual(original["status"], "COMPLETED")
        self.assertEqual(changed["status"], "FAILED")
        self.assertEqual(changed["error_code"], "statement_revision_conflict")
        self.assertEqual(self.database.rows, saved)
        message = self.database.messages["second"]
        self.assertEqual(message["status"], "FAILED")
        self.assertEqual(message["error_code"], "statement_revision_conflict")

    def test_each_identity_leads_to_its_own_decision(self):
        same_rows = {"transactions": self.result.transactions}
        for case, key, result, expected in (
            ("renamed copy", "new.pdf", self.result, "DUPLICATE"),
            (
                "regenerated PDF",
                "new.pdf",
                self.changed_result(**same_rows),
                "DUPLICATE",
            ),
            (
                "same rows, other details",
                "new.pdf",
                self.changed_result(**same_rows, metadata={"other": 1}),
                "FAILED",
            ),
            ("unrelated", "new.pdf", self.changed_result(), "COMPLETED"),
            (
                "reused filename",
                "other/example.pdf",
                self.changed_result(),
                "FAILED",
            ),
        ):
            with self.subTest(case=case):
                self.setUp()
                self.deliver(document())
                try:
                    self.deliver(
                        document(key), message_id="next", result=result
                    )
                except MessageProcessingError as error:
                    self.assertEqual(error.code, "statement_revision_conflict")
                self.assertEqual(
                    self.database.statuses(), ["COMPLETED", expected]
                )
                self.assertEqual(
                    len(self.database.rows),
                    4 if expected == "COMPLETED" else 2,
                )

    def test_worker_that_lost_its_lease_cannot_save(self):
        def read_slowly(*args, **kwargs):
            self.database.expire_leases()
            return self.result

        self.reader.extract_statement.side_effect = read_slowly
        with self.assertLogs("book_keeper", level="WARNING"):
            self.assert_rejected("persistence_not_confirmed", document())
        self.assertEqual(self.database.rows, [])
        self.assertEqual(self.database.commits, 0)

        # The next delivery can take over the abandoned statement.
        self.reader.extract_statement.side_effect = None
        self.assertEqual(self.deliver(document(), message_id="next"), 1)
        self.assertEqual(self.database.statuses(), ["COMPLETED"])
        self.assertEqual(len(self.database.rows), 2)

    def test_statement_held_by_another_worker_is_left_alone(self):
        self.deliver(document("other.pdf"), message_id="earlier")
        statement = self.database.statements["statement-1"]
        statement |= {"status": "IN_PROGRESS", "token": "x", "leased": True}
        self.database.rows.clear()

        self.assert_rejected("statement_in_progress", document("other.pdf"))
        self.assertEqual(statement["token"], "x")
        self.assertEqual(statement["status"], "IN_PROGRESS")
        self.assertEqual(self.database.rows, [])

    def test_unknown_decision_cannot_insert(self):
        self.database.fail(
            "prepare_statement",
            response={"records": [[{"stringValue": "unexpected"}]]},
        )
        self.assert_rejected("persistence_not_confirmed", document())
        self.assertEqual(self.database.rows, [])
        self.assertEqual(self.database.commits, 0)

    def test_invalid_notification_still_records_receipt(self):
        self.writer.receive_message(
            MessageReceipt("queue", "message", 1), "not-json"
        )
        self.assertEqual(self.database.messages["message"]["body"], "not-json")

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

    def keyed(self, *identity, **changes):
        """The same statement, identified by a document key."""
        key = document_key("reader", "synthetic", *identity)
        return replace(self.result, document_key=key, **changes)

    def test_document_key_replaces_the_filename(self):
        week = self.keyed("2026-01-05", "2026-01-10")
        first, second = week.transactions
        voucher = {**first.metadata, "voucher": "synthetic"}
        corrected = [replace(first, metadata=voucher), second]
        other_pdf = {"pdf_sha256": "b" * 64}
        moved = [replace(row, source_uri="moved") for row in week.transactions]
        for case, key, result, expected in (
            (
                "regenerated PDF",
                "example-suffix.pdf",
                replace(week, transactions=moved, **other_pdf),
                "DUPLICATE",
            ),
            (
                "corrected field, renamed",
                "example-suffix.pdf",
                replace(week, transactions=corrected, **other_pdf),
                "FAILED",
            ),
            (
                "corrected total only",
                "example-suffix.pdf",
                replace(week, metadata={"total": "1.00"}, **other_pdf),
                "FAILED",
            ),
            (
                "next week, same filename",
                "other/example.pdf",
                self.keyed("2026-01-12", "2026-01-17", **other_pdf),
                "COMPLETED",
            ),
            (
                "bank statement, same filename",
                "other/example.pdf",
                self.changed_result(),
                "COMPLETED",
            ),
        ):
            with self.subTest(case=case):
                self.setUp()
                self.deliver(document(), result=week)
                try:
                    self.deliver(
                        document(key), message_id="next", result=result
                    )
                except MessageProcessingError as error:
                    self.assertEqual(error.code, "statement_revision_conflict")
                self.assertEqual(
                    self.database.statuses(), ["COMPLETED", expected]
                )

    def test_weeks_without_transactions_stay_distinct(self):
        empty = {"transactions": [], "metadata": {"validated_empty": True}}
        weeks = [
            self.keyed("week 1", **empty, pdf_sha256="1" * 64),
            self.keyed("week 2", **empty, pdf_sha256="2" * 64),
            self.keyed("week 2", **empty, pdf_sha256="3" * 64),
        ]
        for number, week in enumerate(weeks):
            self.deliver(
                document(f"{number}.pdf"), message_id=str(number), result=week
            )
        self.assertEqual(
            self.database.statuses(), ["COMPLETED", "COMPLETED", "DUPLICATE"]
        )

    def test_statements_without_a_key_keep_their_fingerprint(self):
        self.assertEqual(
            result_fingerprint(self.result),
            statement_fingerprint(self.result.transactions),
        )

    def test_incomplete_document_identity_is_rejected(self):
        for parts in (("reader", "account"), ("reader", "", "week")):
            with self.subTest(parts=parts):
                with self.assertRaises(StatementValidationError):
                    document_key(*parts)
