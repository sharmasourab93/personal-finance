"""Offline checks for targeted recovery. No AWS credentials or PDFs required."""

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import boto3

from aws_mocks import aws_client
from book_keeper.database_writer.aurora_client import AuroraClient
from book_keeper.recover import RecoveryBlocked, Target, main, recover
from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)


def record(*values):
    types = {str: "stringValue", int: "longValue", bool: "booleanValue"}
    return {"records": [[{types[type(v)]: v} for v in values]]}


class RecoveryTests(TestCase):
    def setUp(self):
        config = dict(
            region="test",
            cluster_arn="cluster",
            database_name="db",
            secret_arn="secret",
        )
        session = Mock(spec=boto3.Session)
        self.api = session.client.return_value = aws_client("rds-data")
        self.api.begin_transaction.return_value = {"transactionId": "tx"}
        self.api.execute_statement.side_effect = self.query
        with patch.dict(os.environ, AURORA_CONNECTION=json.dumps(config)):
            self.client = AuroraClient(session=session)
        self.lookup = [
            "bucket",
            "private.pdf",
            "version",
            "RETRYABLE_FAILED",
            "timestamp",
            0,
            False,
            True,
            "on",
            "STATEMENT",
        ]
        self.target = Target(uuid4(), "sbi_bank_account", 2)
        self.reader = Mock(spec=StatementExtractionService)
        location = "s3://bucket/private.pdf"
        row = FinancialTransaction(
            location,
            "bank_account",
            "SBI",
            "sbi",
            date(2024, 4, 1),
            "private description",
            Decimal(3),
            "INR",
            "debit",
            Decimal(-3),
            metadata={"balance": "7"},
        )
        self.result = StatementResult(
            self.target.reader,
            "SBI",
            "bank_account",
            location,
            None,
            [row, replace(row, metadata={"balance": "4"})],
            pdf_sha256="a" * 64,
        )
        self.reader.extract_statement.return_value = self.result
        self.overlap = 0
        self.decision = "INSERT"
        self.saved = 2
        self.matched = 2
        self.claimed = 1

    def query(self, *, sql, transactionId, **kwargs):
        self.assertEqual(transactionId, "tx")
        sql = " ".join(sql.split())
        if sql.startswith("SET TRANSACTION"):
            self.assertIn("READ ONLY", sql)
            return {}
        if sql.startswith("SELECT to_regclass"):
            return record(
                getattr(self, "investment_table", False),
                *[False] * 6,
            )
        if sql.startswith(
            "SELECT EXISTS (SELECT 1 FROM source.investment_source_tracker"
        ):
            return record(True)
        if "current_setting" in sql:
            return record(*self.lookup)
        if "WHERE transaction_hash IN" in sql:
            return record(self.overlap)
        if "UPDATE source.bookkeeper_tracker AS t" in sql:
            self.assertIn("status = 'RETRYABLE_FAILED'", sql)
            self.assertIn("document_type = 'STATEMENT'", sql)
            self.assertIn("NOT EXISTS", sql)
            return {"numberOfRecordsUpdated": self.claimed}
        if "SELECT source.prepare_statement" in sql:
            return record(self.decision)
        if "INSERT INTO source.source_tracker" in sql:
            return {"numberOfRecordsUpdated": 2}
        if "UPDATE source.bookkeeper_tracker" in sql:
            return {"numberOfRecordsUpdated": 1}
        if "JOIN source.bookkeeper_tracker t USING" in sql:
            return record(self.saved)
        if "JOIN jsonb_array_elements" in sql:
            return record(self.matched)
        self.fail("unexpected SQL")

    def run_target(self, token=None):
        return recover(
            self.client, self.reader, self.target, apply_token=token
        )

    def test_default_read_only_cli_preserves_repeated_hashes(self):
        output = io.StringIO()
        with (
            patch(
                "book_keeper.recover.build_default_service",
                return_value=self.reader,
            ),
            redirect_stdout(output),
        ):
            code = main(
                [
                    "--statement",
                    str(self.target.uuid),
                    self.target.reader,
                    "2",
                ],
                client=self.client,
            )
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["mode"], "dry-run")
        self.assertEqual((report["rows"], report["distinct_hashes"]), (2, 1))
        self.assertNotIn("private", output.getvalue())
        self.reader.extract_statement.assert_called_once_with(
            "s3://bucket/private.pdf", version_id="version"
        )
        for call in self.api.execute_statement.call_args_list:
            self.assertTrue(
                call.kwargs["sql"]
                .strip()
                .startswith(("SET TRANSACTION", "SELECT"))
            )
        self.api.rollback_transaction.assert_called_once()
        self.api.commit_transaction.assert_not_called()

    def test_investment_rows_block_recovery_before_read(self):
        self.investment_table = True
        with self.assertRaisesRegex(
            RecoveryBlocked, "investment_rows_present"
        ):
            self.run_target()
        self.reader.extract_statement.assert_not_called()

    def test_wrong_state_or_unsafe_source_stops_before_read(self):
        for index, value in [
            (3, "COMPLETED"),
            (3, "FAILED"),
            (3, "IN_PROGRESS"),
            (3, "DUPLICATE"),
            (5, 1),
            (6, True),
            (2, "null"),
            (2, ""),
            (1, "bad?key"),
            (8, "off"),
            (9, "NOTIFICATION"),
        ]:
            with self.subTest(index=index, value=value):
                old = self.lookup[index]
                self.lookup[index] = value
                with self.assertRaises(RecoveryBlocked):
                    self.run_target()
                self.lookup[index] = old
        self.reader.extract_statement.assert_not_called()
        self.api.commit_transaction.assert_not_called()

    def test_expected_count_reader_and_existing_overlap(self):
        for result in [
            replace(self.result, transactions=[]),
            replace(self.result, reader_key="wrong"),
            replace(self.result, pdf_sha256=None),
            replace(self.result, source_uri="different"),
        ]:
            self.reader.extract_statement.return_value = result
            with self.assertRaises(RecoveryBlocked):
                self.run_target()
        self.reader.extract_statement.return_value = self.result
        self.overlap = 1
        with self.assertRaisesRegex(RecoveryBlocked, "overlap"):
            self.run_target()
        self.api.commit_transaction.assert_not_called()

    def test_review_invalidated_by_pdf_version_or_database(self):
        token = self.run_target()["review_token"]
        self.reader.extract_statement.return_value = replace(
            self.result, pdf_sha256="b" * 64
        )
        with self.assertRaisesRegex(RecoveryBlocked, "review_changed"):
            self.run_target(token)
        self.reader.extract_statement.return_value = self.result
        self.lookup[2] = "new-version"
        with self.assertRaisesRegex(RecoveryBlocked, "review_changed"):
            self.run_target(token)
        self.lookup[2] = "version"
        self.client._request["resourceArn"] = "another-cluster"
        with self.assertRaisesRegex(RecoveryBlocked, "review_changed"):
            self.run_target(token)
        self.api.commit_transaction.assert_not_called()

    def test_pre_migration_preview_but_no_apply(self):
        self.lookup[7] = False
        preview = self.run_target()
        self.assertFalse(preview["migration_0008_ready"])
        with self.assertRaisesRegex(
            RecoveryBlocked, "migration_0008_required"
        ):
            self.run_target(preview["review_token"])
        self.api.commit_transaction.assert_not_called()

    def test_one_write_transaction_including_verification(self):
        token = self.run_target()["review_token"]
        self.api.reset_mock()
        self.assertEqual(self.run_target(token)["mode"], "applied")
        self.assertEqual(self.api.begin_transaction.call_count, 2)
        self.api.rollback_transaction.assert_called_once()
        self.api.commit_transaction.assert_called_once()
        self.assertEqual(self.api.method_calls[-1][0], "commit_transaction")

    def test_apply_rolls_back_claim_on_conflict_or_partial_result(self):
        token = self.run_target()["review_token"]
        for attr, value in [
            ("claimed", 0),
            ("decision", "DUPLICATE"),
            ("saved", 0),
            ("matched", 1),
        ]:
            with self.subTest(attr=attr):
                self.api.reset_mock()
                with (
                    patch.object(self, attr, value),
                    self.assertRaises(RecoveryBlocked),
                ):
                    self.run_target(token)
                self.assertEqual(self.api.rollback_transaction.call_count, 2)
                self.api.commit_transaction.assert_not_called()

    def test_bad_inputs_before_connecting(self):
        args = ["--statement", str(self.target.uuid), "sbi_bank_account", "2"]
        other = ["--statement", str(uuid4()), "hdfc_credit_card", "3"]
        for options in [
            args + args,
            args + other + ["--apply", "a" * 64],
            args + ["--apply", "bad"],
            args + ["--apply", "a" * 64, "--dry-run"],
            args[:-1] + ["0"],
        ]:
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(options, client=self.client)
        self.api.begin_transaction.assert_not_called()

    def test_failed_preview_is_sanitized_and_next_target_runs(self):
        output = io.StringIO()
        self.reader.extract_statement.side_effect = [
            RuntimeError("private.pdf"),
            self.result,
        ]
        args = [
            "--dry-run",
            "--statement",
            str(uuid4()),
            self.target.reader,
            "2",
            "--statement",
            str(self.target.uuid),
            self.target.reader,
            "2",
        ]
        with (
            patch(
                "book_keeper.recover.build_default_service",
                return_value=self.reader,
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(main(args, client=self.client), 1)
        self.assertNotIn("private", output.getvalue())
        self.assertEqual(len(output.getvalue().splitlines()), 2)
        self.assertEqual(self.api.rollback_transaction.call_count, 2)
        self.api.commit_transaction.assert_not_called()
