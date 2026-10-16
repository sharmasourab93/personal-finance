"""S3 retrieval and extraction checks using synthetic data and mocked AWS."""

from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from book_keeper.statement_readers.api import extract_transactions
from book_keeper.statement_readers.exceptions import (
    DocumentNotFoundError,
    DocumentReadError,
    UnsupportedStatementError,
)
from book_keeper.statement_readers.storage.s3_document_store import (
    S3DocumentStore,
)
from tests.statement_readers.test_statement_readers import SCAPIA, context_for


class S3StatementReadingTests(TestCase):
    """Exercise the default S3 path without credentials or network access."""

    def setUp(self) -> None:
        self.bucket = "synthetic-statements"
        self.key = "pfin-sourab/statements/credit card/statement + copy.pdf"
        self.location = f"s3://{self.bucket}/{self.key}"
        self.client = Mock()
        self.client.get_object.return_value = {
            "Body": BytesIO(b"synthetic-pdf-bytes")
        }
        self.create_client = self.enterContext(
            patch("boto3.client", return_value=self.client)
        )

    def test_retrieval_preserves_full_key_bytes_and_source_metadata(
        self,
    ) -> None:
        statement = S3DocumentStore().read(self.location)

        self.create_client.assert_called_once_with("s3")
        self.client.get_object.assert_called_once_with(
            Bucket=self.bucket, Key=self.key
        )
        self.assertEqual(statement.content, b"synthetic-pdf-bytes")
        self.assertEqual(statement.source_uri, self.location)
        self.assertEqual(
            statement.metadata,
            {"storage": "s3", "bucket": self.bucket, "key": self.key},
        )

    def test_public_api_fetches_s3_pdf_and_returns_grouped_transactions(
        self,
    ) -> None:
        pdf = context_for(SCAPIA).pdf_document.pdf
        with patch(
            "book_keeper.statement_readers.pdf.pdf_document_reader.pdfplumber.open",
            return_value=pdf,
        ) as opened:
            output = extract_transactions([self.location], passwords={})

        self.client.get_object.assert_called_once_with(
            Bucket=self.bucket, Key=self.key
        )
        self.assertEqual(
            opened.call_args.args[0].getvalue(), b"synthetic-pdf-bytes"
        )
        self.assertEqual(set(output), {"federal_credit_card"})
        rows = output["federal_credit_card"]
        self.assertEqual(
            [row["signed_amount"] for row in rows], [120.0, -100.0]
        )
        self.assertEqual(rows[0]["transaction_date"], "2026-09-10")
        self.assertTrue(
            all(row["source_uri"] == self.location for row in rows)
        )
        pdf.close.assert_called_once()

    def test_missing_object_or_bucket_raises_document_not_found(self) -> None:
        for code in ("NoSuchKey", "NoSuchBucket", "404"):
            with self.subTest(code=code):
                self.client.get_object.side_effect = ClientError(
                    {"Error": {"Code": code}}, "GetObject"
                )
                with self.assertRaises(DocumentNotFoundError):
                    extract_transactions([self.location], passwords={})

    def test_access_denied_raises_document_read_error(self) -> None:
        self.client.get_object.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied"}}, "GetObject"
        )
        with self.assertRaises(DocumentReadError):
            extract_transactions([self.location], passwords={})

    def test_invalid_s3_locations_are_rejected_before_aws_access(self) -> None:
        for location in ("s3:///statement.pdf", "s3://synthetic-statements"):
            with self.subTest(location=location):
                with self.assertRaises(DocumentReadError):
                    S3DocumentStore().read(location)
        self.create_client.assert_not_called()

    def test_empty_s3_object_fails_before_pdf_opening(self) -> None:
        self.client.get_object.return_value = {"Body": BytesIO(b"")}
        with patch(
            "book_keeper.statement_readers.pdf.pdf_document_reader.pdfplumber.open"
        ) as opened:
            with self.assertRaisesRegex(DocumentReadError, "empty"):
                extract_transactions([self.location], passwords={})
        opened.assert_not_called()

    def test_unsupported_s3_statement_fails_and_closes_pdf(self) -> None:
        pdf = context_for("Unrelated synthetic document").pdf_document.pdf
        with patch(
            "book_keeper.statement_readers.pdf.pdf_document_reader.pdfplumber.open",
            return_value=pdf,
        ):
            with self.assertRaises(UnsupportedStatementError):
                extract_transactions([self.location], passwords={})
        pdf.close.assert_called_once()
