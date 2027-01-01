"""Ingestion, retry, and SQL contract tests with no external service calls."""

import json
import os
import runpy
import traceback
from dataclasses import replace
from decimal import Decimal
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, call, patch

from botocore.exceptions import ClientError, ReadTimeoutError
from pdfminer.pdfdocument import PDFEncryptionError

from aws_mocks import aws_client
from book_keeper.book_keeper import BookKeeper
from book_keeper.database_writer import aurora_client
from book_keeper.database_writer.aurora_client import AuroraClient
from book_keeper.database_writer.aurora_writer import (
    AuroraWriter,
    StatementBusyError,
    StatementPersistenceError,
)
from book_keeper.database_writer.serialization import (
    encode_source_row,
    source_batches,
)
from book_keeper.ingestion_models import (
    MessageReceipt,
    StatementClaim,
    StatementRevision,
)
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import (
    DocumentReadError,
    EncryptedDocumentError,
    StatementValidationError,
    UnsupportedStatementError,
)
from book_keeper.statement_readers.readers.credit_cards import (
    FederalCreditCardReader,
)
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)
from tests.book_keeper.fake_database import FakeDatabase
from tests.book_keeper.samples import SCAPIA, context_for, document

# Importing the Lambda initializes its client. Keep unit tests offline even if
# the developer has configured a real AURORA_CONNECTION in the shell.
with patch.dict(os.environ, {"AURORA_CONNECTION": ""}):
    from book_keeper import lambda_handler as entry


RESUMING = ClientError(
    {"Error": {"Code": "DatabaseResumingException"}}, "ExecuteStatement"
)


def event(*groups):
    return {
        "Records": [
            {
                "eventSource": "aws:sqs",
                "eventSourceARN": "queue",
                "messageId": str(index),
                "attributes": {"ApproximateReceiveCount": "2"},
                "body": json.dumps({"Records": records}),
            }
            for index, records in enumerate(groups)
        ]
    }


class IngestionTests(TestCase):
    def setUp(self):
        self.writer = Mock(spec=AuroraWriter)
        self.reader = Mock(spec=StatementExtractionService)
        self.writer.receive_message.return_value = "owner"
        self.claim = StatementClaim("statement", "token")
        self.writer.claim_statement.return_value = self.claim
        self.result = FederalCreditCardReader().read(context_for(SCAPIA))
        self.reader.extract_statement.return_value = self.result
        self.keeper = BookKeeper(self.writer, self.reader)
        self.client = Mock(spec=AuroraClient)
        self.enterContext(patch.object(entry, "AURORA_CLIENT", self.client))
        self.enterContext(patch.object(entry, "BOOK_KEEPER", self.keeper))

    def test_full_result_saved_after_versioned_read_and_before_ack(self):
        history = Mock()
        history.attach_mock(self.writer, "writer")
        history.attach_mock(self.reader, "reader")
        payload = event([document("card+file%2Bcopy.pdf")])
        response = entry.handler(payload, None)
        self.assertEqual(response, {"processed_statements": 1})
        receipt = MessageReceipt("queue", "0", 2)
        revision = StatementRevision(
            "synthetic-bucket", "card file+copy.pdf", "v1"
        )
        self.assertEqual(
            history.mock_calls,
            [
                call.writer.receive_message(
                    receipt, payload["Records"][0]["body"]
                ),
                call.writer.update_message(
                    receipt,
                    "owner",
                    "IN_PROGRESS",
                    validation_status="VALID",
                    revisions=[revision],
                ),
                call.writer.claim_statement(revision),
                call.reader.extract_statement(
                    revision.location, version_id="v1"
                ),
                call.writer.save_statement(self.claim, self.result),
                call.writer.update_message(receipt, "owner", "COMPLETED"),
            ],
        )

    def test_mixed_documents_and_retry_skip_completed_revisions(self):
        docs = [document(version=str(i)) for i in range(5)]
        self.writer.claim_statement.side_effect = [
            self.claim,
            self.claim,
            self.claim,
            None,
            self.claim,
        ]
        self.reader.extract_statement.side_effect = [
            self.result,
            DocumentReadError("private"),
            self.result,
            self.result,
        ]
        with self.assertRaisesRegex(
            entry.StatementIngestionError, "document_read_failed"
        ):
            entry.handler(event(docs), None)
        self.assertEqual(self.writer.save_statement.call_count, 3)
        self.writer.fail_statement.assert_called_once_with(
            self.claim, "RETRYABLE_FAILED", "document_read_failed"
        )
        self.assertEqual(
            self.writer.update_message.call_args.args[2], "RETRYABLE_FAILED"
        )
        self.writer.claim_statement.side_effect = [
            None,
            self.claim,
            None,
            None,
            None,
        ]
        self.reader.extract_statement.side_effect = None
        self.assertEqual(
            entry.handler(event(docs), None), {"processed_statements": 1}
        )
        self.assertEqual(
            self.reader.extract_statement.call_args.kwargs["version_id"], "1"
        )
        self.assertEqual(
            self.writer.update_message.call_args.args[2], "COMPLETED"
        )

    def test_encrypted_pdf_fails_independently_and_next_pdf_is_saved(self):
        self.keeper.statement_reader = build_default_service()
        client = aws_client("s3")
        client.get_object.side_effect = [
            {"Body": BytesIO(b"locked")},
            {"Body": BytesIO(b"plain")},
        ]
        second_claim = StatementClaim("second", "token")
        self.writer.claim_statement.side_effect = [self.claim, second_claim]
        pdf = context_for(SCAPIA).pdf_document.pdf
        with (
            patch("boto3.client", return_value=client),
            patch(
                "pdfplumber.open", side_effect=[PDFEncryptionError(), pdf]
            ) as opened,
            self.assertRaisesRegex(
                entry.StatementIngestionError, "encrypted_pdf"
            ),
        ):
            entry.handler(
                event([document("one.pdf"), document("two.pdf")]), None
            )
        self.assertEqual(
            [c.args[0].getvalue() for c in opened.call_args_list],
            [b"locked", b"plain"],
        )
        self.writer.fail_statement.assert_called_once_with(
            self.claim, "FAILED", "encrypted_pdf"
        )
        self.writer.save_statement.assert_called_once()
        self.assertEqual(
            self.writer.save_statement.call_args.args[0], second_claim
        )
        self.assertEqual(
            self.writer.update_message.call_args.args[2], "FAILED"
        )
        self.assertEqual(
            self.writer.update_message.call_args.kwargs["error_code"],
            "encrypted_pdf",
        )

    def test_malformed_middle_record_does_not_discard_neighbors(self):
        bad = document()
        del bad["s3"]["object"]["versionId"]
        with self.assertRaisesRegex(
            entry.StatementIngestionError, "invalid_message"
        ):
            entry.handler(
                event([document(), bad, document(version="v2")]), None
            )
        self.assertEqual(self.writer.save_statement.call_count, 2)
        self.assertEqual(
            self.writer.update_message.call_args.kwargs["validation_status"],
            "INVALID",
        )
        self.assertEqual(
            self.writer.update_message.call_args.args[2], "FAILED"
        )

    def test_database_failure_does_not_stop_later_document_or_next_message(
        self,
    ):
        self.writer.save_statement.side_effect = [
            RuntimeError("private"),
            None,
            None,
        ]
        self.writer.fail_statement.side_effect = RuntimeError("private")
        with self.assertRaises(entry.StatementIngestionError):
            entry.handler(
                event(
                    [document(), document(version="v2")],
                    [document(version="v3")],
                ),
                None,
            )
        self.assertEqual(self.writer.save_statement.call_count, 3)
        self.assertEqual(
            [c.args[2] for c in self.writer.update_message.call_args_list],
            ["IN_PROGRESS", "RETRYABLE_FAILED", "IN_PROGRESS", "COMPLETED"],
        )

    def test_retryable_failure_takes_precedence_and_each_error_is_recorded(
        self,
    ):
        self.reader.extract_statement.side_effect = [
            DocumentReadError("private"),
            UnsupportedStatementError("private"),
        ]
        with self.assertRaisesRegex(
            entry.StatementIngestionError, "document_read_failed"
        ):
            entry.handler(event([document(), document(version="b")]), None)
        self.assertEqual(
            [c.args[1] for c in self.writer.fail_statement.call_args_list],
            ["RETRYABLE_FAILED", "FAILED"],
        )
        self.assertEqual(
            self.writer.update_message.call_args.args[2], "RETRYABLE_FAILED"
        )
        self.writer.save_statement.assert_not_called()

    def test_busy_statement_is_not_failed_by_non_owner(self):
        self.writer.claim_statement.side_effect = [
            StatementBusyError(),
            self.claim,
        ]
        with self.assertRaisesRegex(
            entry.StatementIngestionError, "statement_in_progress"
        ):
            entry.handler(event([document(), document(version="other")]), None)
        self.writer.fail_statement.assert_not_called()
        self.writer.save_statement.assert_called_once()

    def test_completed_delivery_is_not_decoded_again(self):
        self.writer.receive_message.return_value = None
        payload = event([])
        payload["Records"][0]["body"] = "invalid"
        self.assertEqual(
            entry.handler(payload, None), {"processed_statements": 0}
        )
        self.writer.claim_statement.assert_not_called()
        self.writer.update_message.assert_not_called()

    def test_invalid_json_is_tracked_before_decode(self):
        payload = event([])
        payload["Records"][0]["body"] = "invalid"
        with self.assertRaisesRegex(
            entry.StatementIngestionError, "invalid_message"
        ):
            entry.handler(payload, None)
        self.writer.receive_message.assert_called_once()
        self.writer.update_message.assert_called_once_with(
            MessageReceipt("queue", "0", 2),
            "owner",
            "FAILED",
            validation_status="INVALID",
            error_code="invalid_message",
        )

    def test_untrusted_events_and_unversioned_or_ambiguous_keys_fail_closed(
        self,
    ):
        deleted = document()
        deleted["eventName"] = "ObjectRemoved:Delete"
        for payload in [
            {"unknown": 1},
            {"Records": []},
            {"Records": "invalid"},
            {"Records": [None]},
            event([]),
            event([None]),
            event([deleted]),
            event([document(version=None)]),
            *[
                event([document(k)])
                for k in ("", "%2Fexample.pdf", "a%3Fb.pdf", "a%23b.pdf")
            ],
        ]:
            with (
                self.subTest(payload=payload),
                self.assertRaises(entry.StatementIngestionError),
            ):
                entry.handler(payload, None)
        self.writer.claim_statement.assert_not_called()

    def test_malformed_receipt_and_nested_s3_identity_are_invalid(self):
        for attributes in (None, {"ApproximateReceiveCount": None}):
            payload = event([document()])
            payload["Records"][0]["attributes"] = attributes
            with (
                self.subTest(attributes=attributes),
                self.assertRaisesRegex(
                    entry.StatementIngestionError, "invalid_message"
                ),
            ):
                entry.handler(payload, None)
        self.writer.receive_message.assert_not_called()
        for s3 in (None, {}):
            with (
                self.subTest(s3=s3),
                self.assertRaisesRegex(
                    entry.StatementIngestionError, "invalid_message"
                ),
            ):
                entry.handler(event([dict(document(), s3=s3)]), None)
        self.writer.claim_statement.assert_not_called()

    def test_s3_configuration_test_is_tracked_without_pdf_work(self):
        payload = event([])
        payload["Records"][0]["body"] = json.dumps(
            {"Service": "Amazon S3", "Event": "s3:TestEvent"}
        )
        self.assertEqual(
            entry.handler(payload, None), {"processed_statements": 0}
        )
        self.writer.claim_statement.assert_not_called()
        self.assertEqual(
            self.writer.update_message.call_args.args[2], "COMPLETED"
        )

    def test_manual_probe_requires_successful_query(self):
        self.assertEqual(
            entry.handler({"action": "test_aurora_connection"}, None),
            {"aurora_connected": True},
        )
        self.client.wait_until_ready.assert_called_once_with(
            timeout_seconds=60
        )
        self.client.wait_until_ready.side_effect = (
            aurora_client.AuroraStartupError("aurora_probe_invalid_result")
        )
        with self.assertRaises(entry.StatementIngestionError):
            entry.handler({}, None)
        self.client.execute_statement.assert_not_called()
        self.writer.receive_message.assert_not_called()

    def test_failure_logs_and_traceback_hide_payload_and_provider_details(
        self,
    ):
        denied = DocumentReadError("private")
        denied.__cause__ = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "private"}},
            "GetObject",
        )
        for exc, reason in [
            (denied, "aws_access_denied"),
            (EncryptedDocumentError("private"), "encrypted_pdf"),
            (
                StatementPersistenceError("private"),
                "persistence_not_confirmed",
            ),
            (RuntimeError("private"), "processing_failed"),
        ]:
            self.reader.extract_statement.side_effect = exc
            with (
                self.subTest(reason=reason),
                self.assertLogs("book_keeper") as logs,
            ):
                with self.assertRaisesRegex(
                    entry.StatementIngestionError, reason
                ) as caught:
                    entry.handler(event([document("sample.pdf")]), None)
                diagnostic = "".join(
                    traceback.format_exception(caught.exception)
                ) + "".join(logs.output)
                for marker in ("private", "synthetic-bucket", "secret"):
                    self.assertNotIn(marker, diagnostic)
                self.assertEqual(
                    self.failures(logs),
                    [
                        {
                            "event": "failure",
                            "reason": reason,
                            "item": "sample.pdf",
                            "attempt": 2,
                        }
                    ],
                )

    @staticmethod
    def failures(logs):
        lines = [json.loads(record.getMessage()) for record in logs.records]
        return [line for line in lines if line["event"] == "failure"]

    def test_a_file_that_waited_for_the_database_is_named_too(self):
        self.client.wait_until_ready.side_effect = (
            aurora_client.AuroraStartupError("aurora_probe_unavailable")
        )
        with self.assertLogs(entry.logger) as logs:
            with self.assertRaises(entry.StatementIngestionError):
                entry.handler(event([document("sample.pdf")]), None)
        (line,) = self.failures(logs)
        self.assertEqual(
            (line["reason"], line["item"], line["attempt"]),
            ("aurora_probe_unavailable", "sample.pdf", 2),
        )

    def test_s3_reader_receives_version_and_passes_typed_result_without_printing(
        self,
    ):
        self.keeper.statement_reader = build_default_service()
        client = aws_client("s3")
        client.get_object.return_value = {"Body": BytesIO(b"synthetic-pdf")}
        pdf = context_for(SCAPIA).pdf_document.pdf
        with (
            patch("boto3.client", return_value=client),
            patch("pdfplumber.open", return_value=pdf),
            patch("builtins.print") as output,
        ):
            entry.handler(event([document()]), None)
        client.get_object.assert_called_once_with(
            Bucket="synthetic-bucket",
            Key="statements/example.pdf",
            VersionId="v1",
        )
        result = self.writer.save_statement.call_args.args[1]
        self.assertEqual(
            [t.signed_amount for t in result.transactions],
            [Decimal("120"), Decimal("-100")],
        )
        self.assertEqual(
            Decimal(result.metadata["reported_debit_total"]), Decimal("120")
        )
        output.assert_not_called()
        pdf.close.assert_called_once()


class ColdStartIngestionTests(TestCase):
    def test_a_failed_start_names_the_file_and_the_next_attempt_connects(self):
        client = Mock()
        settings = {
            "AURORA_CONNECTION": "/test/connection",
            "INPUT_OBJECT_PREFIX": "statements/",
        }
        with (
            patch.dict(os.environ, settings),
            patch.object(entry, "AURORA_CLIENT", None),
            patch.object(entry, "BOOK_KEEPER", None),
            patch.object(
                entry,
                "AuroraClient",
                side_effect=[
                    aurora_client.AuroraStartupError(
                        "aurora_parameter_unavailable"
                    ),
                    client,
                ],
            ),
        ):
            with (
                self.assertLogs(entry.logger) as logs,
                self.assertRaises(entry.StatementIngestionError),
            ):
                entry.handler(event([document("sample.pdf")]), None)
            self.assertEqual(
                json.loads(logs.records[0].getMessage()),
                {
                    "event": "failure",
                    "reason": "aurora_parameter_unavailable",
                    "item": "sample.pdf",
                    "attempt": 2,
                },
            )
            self.assertEqual(
                entry.handler({}, None), {"aurora_connected": True}
            )
            client.wait_until_ready.assert_called_once()

    def test_45_second_resume_precedes_all_writes_without_replay(self):
        elapsed = 0.0

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds
            self.assertLess(elapsed, 120)

        ssm, probe = aws_client("ssm"), aws_client("rds-data")
        database = FakeDatabase()
        config = dict(
            region="ap-south-1",
            cluster_arn="db",
            database_name="test",
            secret_arn="secret",
        )
        ssm.get_parameter.return_value = {
            "Parameter": {"Type": "SecureString", "Value": json.dumps(config)}
        }

        def check(**request):
            self.assertEqual(request["sql"], "SELECT 1")
            self.assertFalse(database.calls)
            if probe.execute_statement.call_count == 1:
                raise ReadTimeoutError(endpoint_url="offline")
            if elapsed < 45:
                raise RESUMING
            return {"records": [[{"longValue": 1}]]}

        probe.execute_statement.side_effect = check
        context = Mock(spec_set=["get_remaining_time_in_millis"])
        context.get_remaining_time_in_millis.side_effect = lambda: int(
            (120 - elapsed) * 1000
        )
        statement = FederalCreditCardReader().read(context_for(SCAPIA))
        with (
            patch.dict(os.environ, {"AURORA_CONNECTION": "/test/connection"}),
            patch("boto3.client", side_effect=[ssm, database, probe]),
            patch.object(aurora_client, "monotonic", lambda: elapsed),
            patch.object(aurora_client, "sleep", advance),
            patch.object(
                StatementExtractionService,
                "extract_statement",
                return_value=statement,
            ) as extract,
        ):
            module = runpy.run_path(
                entry.__file__, run_name="book_keeper._startup"
            )
            probe.execute_statement.assert_not_called()
            response = module["handler"](event([document()]), context)

        self.assertEqual(response, {"processed_statements": 1})
        self.assertGreaterEqual(elapsed, 45)
        extract.assert_called_once()
        self.assertEqual(database.statuses(), ["COMPLETED"])
        self.assertEqual(len(database.rows), 2)
        for operation in ("receive_message", "claim_statement", "insert_rows"):
            self.assertEqual(database.calls[operation], 1)
        self.assertEqual((database.commits, database.rollbacks), (1, 0))


class WriterTests(TestCase):
    def setUp(self):
        self.database = FakeDatabase()
        self.client = self.database.connect()
        self.writer = AuroraWriter(self.client)
        self.revision = StatementRevision("bucket", "private.pdf", "v1")
        self.claim = self.writer.claim_statement(self.revision)
        self.result = FederalCreditCardReader().read(context_for(SCAPIA))

    @property
    def statement(self):
        return self.database.statements[self.claim.statement_uuid]

    def assert_nothing_saved(self):
        self.assertEqual(self.database.rows, [])
        self.assertEqual(self.statement["status"], "IN_PROGRESS")
        self.assertEqual(
            (self.database.commits, self.database.rollbacks), (0, 1)
        )

    def test_every_column_and_raw_fields_saved_together(self):
        t = replace(
            self.result.transactions[0],
            reference_number="00012",
            amount=Decimal("123456789012345.12345"),
            metadata={
                "page_number": 3,
                "value_date": "2026-09-11",
                "balance": "-1.23",
                "transaction_time": "11:59",
            },
        )
        result = replace(self.result, transactions=[t])
        self.assertTrue(self.writer.save_statement(self.claim, result))

        (row,) = self.database.rows
        self.assertEqual(row["amount"], "123456789012345.12345")
        self.assertEqual(row["raw_fields"]["metadata"], t.metadata)
        for field, value in [
            ("statement_uuid", self.claim.statement_uuid),
            ("reference_number", "00012"),
            ("running_balance", "-1.23"),
            ("value_date", "2026-09-11"),
            ("transaction_time", "11:59"),
            ("source_page_number", 3),
        ]:
            self.assertEqual(row[field], value)
        for field, value in [
            ("status", "COMPLETED"),
            ("institution_code", result.reader_key),
            ("statement_type", result.source_type),
            ("metadata", result.metadata),
        ]:
            self.assertEqual(self.statement[field], value)
        self.assertEqual(
            [self.statement["period_start"], self.statement["period_end"]],
            result.metadata["statement_period"],
        )
        self.assertEqual(
            (self.database.commits, self.database.rollbacks), (1, 0)
        )

    def test_failure_requires_exactly_one_updated_claim(self):
        for response in (
            {},
            {"numberOfRecordsUpdated": 0},
            {"numberOfRecordsUpdated": 2},
        ):
            with self.subTest(response=response):
                self.database.fail("fail_statement", response=response)
                with self.assertRaises(StatementPersistenceError):
                    self.writer.fail_statement(self.claim, "FAILED", "invalid")
        self.writer.fail_statement(self.claim, "FAILED", "invalid")
        self.assertEqual(self.statement["status"], "FAILED")
        self.assertEqual(self.statement["error_code"], "invalid")

    def test_only_the_current_owner_can_record_a_failure(self):
        stranger = replace(self.claim, token="stranger")
        with self.assertRaises(StatementPersistenceError):
            self.writer.fail_statement(stranger, "FAILED", "invalid")
        self.database.expire_leases()
        with self.assertRaises(StatementPersistenceError):
            self.writer.fail_statement(self.claim, "FAILED", "invalid")
        self.assertEqual(self.statement["status"], "IN_PROGRESS")

    def test_claim_is_exclusive_until_it_expires_or_fails(self):
        with self.assertRaises(StatementBusyError):
            self.writer.claim_statement(self.revision)
        self.database.expire_leases()
        second = self.writer.claim_statement(self.revision)
        self.assertEqual(second.statement_uuid, self.claim.statement_uuid)
        self.assertNotEqual(second.token, self.claim.token)
        self.writer.fail_statement(second, "RETRYABLE_FAILED", "invalid")
        third = self.writer.claim_statement(self.revision)
        self.assertEqual(self.statement["attempts"], 3)

        self.writer.save_statement(third, self.result)
        self.assertIsNone(self.writer.claim_statement(self.revision))

    def test_lost_failure_update_preserves_the_original_reader_error(self):
        self.database.expire_leases()

        def read(*args, **kwargs):
            self.database.expire_leases()
            raise DocumentReadError("private")

        reader = Mock(spec=StatementExtractionService)
        reader.extract_statement.side_effect = read
        with (
            self.assertLogs("book_keeper", level="WARNING") as logs,
            self.assertRaises(DocumentReadError),
        ):
            BookKeeper(self.writer, reader).process_statement(self.revision)
        self.assertIn("statement_failure_write_failed", logs.output[0])
        self.assertNotIn("private", logs.output[0])

    def test_byte_limit_counts_utf8_brackets_and_commas(self):
        first, second = self.result.transactions

        def padded_row(extra):
            return replace(first, metadata={"note": "\u20b9" + "x" * extra})

        for trailing in ([], [second]):
            with self.subTest(rows=1 + len(trailing)):
                encoded = [
                    encode_source_row(i, row)
                    for i, row in enumerate([padded_row(0), *trailing], 1)
                ]
                payload = "[" + ",".join(encoded) + "]"
                free = 256 * 1024 - len(payload.encode("utf-8"))
                exact = source_batches([padded_row(free), *trailing])
                self.assertEqual(len(exact), 1)
                self.assertEqual(len(exact[0]), 1 + len(trailing))
                over = [padded_row(free + 1), *trailing]
                if trailing:
                    self.assertEqual(
                        [len(b) for b in source_batches(over)], [1, 1]
                    )
                else:
                    with self.assertRaises(StatementValidationError):
                        source_batches(over)

    def test_oversized_late_row_fails_before_opening_a_transaction(self):
        row = self.result.transactions[0]
        oversized = replace(row, description="private" + "\u20b9" * 50000)
        result = replace(self.result, transactions=[row] * 100 + [oversized])
        with self.assertRaises(StatementValidationError) as caught:
            self.writer.save_statement(self.claim, result)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(self.database.calls["begin"], 0)

    def test_expired_claim_short_insert_or_failed_completion_rolls_back(self):
        for operation, response in (
            ("prepare_statement", {}),
            ("insert_rows", {"numberOfRecordsUpdated": 1}),
            ("complete_statement", {}),
        ):
            with self.subTest(operation=operation):
                self.setUp()
                self.database.fail(operation, response=response)
                with self.assertRaises(StatementPersistenceError):
                    self.writer.save_statement(self.claim, self.result)
                self.assert_nothing_saved()

    def test_repeated_rows_are_all_saved_across_batches(self):
        result = replace(
            self.result, transactions=[self.result.transactions[0]] * 101
        )
        self.writer.save_statement(self.claim, result)
        self.assertEqual(self.database.calls["insert_rows"], 2)
        self.assertEqual(
            [row["source_row_locator"] for row in self.database.rows],
            [str(number) for number in range(1, 102)],
        )
        hashes = {row["transaction_hash"] for row in self.database.rows}
        self.assertEqual(len(hashes), 1)

    def test_second_batch_failure_rolls_back_the_first(self):
        result = replace(
            self.result, transactions=[self.result.transactions[0]] * 101
        )
        self.database.fail("insert_rows", on_call=2, error=RuntimeError())
        with self.assertRaises(RuntimeError):
            self.writer.save_statement(self.claim, result)
        self.assertEqual(self.database.calls["insert_rows"], 2)
        self.assert_nothing_saved()

    def test_validated_empty_statement_with_no_period(self):
        result = replace(
            self.result, transactions=[], metadata={"validated_empty": True}
        )
        self.writer.save_statement(self.claim, result)
        self.assertEqual(self.statement["status"], "COMPLETED")
        self.assertIsNone(self.statement["period_start"])
        self.assertIsNone(self.statement["period_end"])
        self.assertEqual(self.database.calls["insert_rows"], 0)

    def test_resume_retries_only_outside_transaction(self):
        self.database.fail("probe", error=RESUMING)
        with patch.object(aurora_client, "sleep") as sleep:
            response = self.client.execute_statement("SELECT 1")
            self.assertEqual(response, {"records": [[{"longValue": 1}]]})
            sleep.assert_called_once_with(5)

            self.database.fail("probe", error=RESUMING)
            with (
                self.assertRaises(ClientError),
                self.client.transaction() as transaction_id,
            ):
                self.client.execute_statement(
                    "SELECT 1", transaction_id=transaction_id
                )
            sleep.assert_called_once()
        self.assertEqual(self.database.rollbacks, 1)
