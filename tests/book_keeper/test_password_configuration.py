"""Keep password configuration out of the BookKeeper public API."""

import os
from unittest import TestCase
from unittest.mock import patch

from pdfminer.pdfdocument import PDFPasswordIncorrect

from book_keeper.statement_readers.api import (
    build_default_service,
    extract_transactions,
)
from book_keeper.statement_readers.exceptions import EncryptedDocumentError


class PasswordConfigurationTests(TestCase):
    def test_legacy_password_arguments_are_rejected(self):
        for api, args in (
            (build_default_service, ()),
            (extract_transactions, ([],)),
        ):
            for option in ("passwords", "config_path"):
                with self.subTest(api=api.__name__, option=option):
                    with self.assertRaisesRegex(TypeError, option):
                        api(*args, **{option: None})

    def test_legacy_environment_does_not_unlock_documents(self):
        with (
            patch.dict(os.environ, {"STATEMENT_PASSWORDS": "invalid-json"}),
            patch("pathlib.Path.is_file", return_value=True),
            patch("pathlib.Path.exists", return_value=True),
            patch("pathlib.Path.read_bytes", return_value=b"synthetic"),
            patch(
                "pdfplumber.open", side_effect=PDFPasswordIncorrect()
            ) as opened,
        ):
            with self.assertRaises(EncryptedDocumentError):
                extract_transactions(["statement.pdf"])
        opened.assert_called_once()
        self.assertNotIn("password", opened.call_args.kwargs)
