"""Opt-in integration checks against private PDFs, with sanitized assertions.

Run from the repo root: python -m tests.statement_readers.test_private_statements
No private PDF bytes, passwords, balances, or transaction text are stored here.
"""

from __future__ import annotations

import json
import os
import re
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from book_keeper.statement_readers.api import (
    build_default_service,
    extract_transactions,
)
from book_keeper.statement_readers.exceptions import MissingPasswordError
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.passwords.environment_password_provider import (
    EnvironmentPasswordProvider,
)
from book_keeper.statement_readers.passwords.password_request import (
    PasswordRequest,
)
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PRIVATE_CONFIG_PATH = (
    REPOSITORY_ROOT / "book_keeper" / "statement_readers" / "config.json"
)

if __name__ == "__main__":
    os.environ["PERSONAL_FINANCE_PRIVATE_TESTS"] = "1"

# Counts independently established from dated rows in the supplied layouts.
EXPECTED = {
    "BOB": ("bob_bank_account", 15),
    "Federal-CC": ("federal_credit_card", 2),
    "HDFC": ("hdfc_bank_account", 1),
    "HDFC-CC": ("hdfc_credit_card", 5),
    "ICICI": ("icici_bank_account", 3),
    "ICICI-CC": ("icici_credit_card", 55),
    "SBI": ("sbi_bank_account", 17),
    "SBI-CC": ("sbi_credit_card", 7),
}


@unittest.skipUnless(
    os.environ.get("PERSONAL_FINANCE_PRIVATE_TESTS") == "1",
    "Private statement validation is opt-in",
)
class PrivateStatementTests(unittest.TestCase):
    """Compare parser output to independent PDF words and API serialization."""

    @classmethod
    def setUpClass(cls) -> None:
        # Local fixture setup emulates deployment: only this test harness reads
        # the file, and the module receives its unchanged dictionary as JSON.
        if "STATEMENT_PASSWORDS" not in os.environ:
            environment = patch.dict(
                os.environ,
                {
                    "STATEMENT_PASSWORDS": PRIVATE_CONFIG_PATH.read_text(
                        encoding="utf-8"
                    ),
                },
            )
            environment.start()
            cls.addClassCleanup(environment.stop)
        cls.paths = {
            p.parent.name: p
            for p in (REPOSITORY_ROOT / "financial_data").rglob("*.pdf")
        }
        cls.results = {}
        cls.audits = {}
        cls.errors = {}
        service = build_default_service()
        for name, path in cls.paths.items():
            if name not in EXPECTED:
                continue
            try:
                statement = StatementInput("renamed.pdf", path.read_bytes())
                candidates = (
                    EnvironmentPasswordProvider().get_password_candidates(
                        PasswordRequest(statement)
                    )
                )
                with PdfDocumentReader().open(
                    statement, candidates
                ) as document:
                    context = StatementContext(statement, document)
                    reader = service._reader_registry.resolve(context)
                    cls.results[name] = reader.read(context)
                    if name in {"BOB", "HDFC", "ICICI", "SBI"}:
                        cls.audits[name] = cls._bank_word_audit(
                            name, document.pdf.pages
                        )
                    elif name == "HDFC-CC":
                        cls.audits[name] = cls._hdfc_card_audit(
                            document.pdf.pages
                        )
                    elif name == "ICICI-CC":
                        cls.audits[name] = cls._icici_card_audit(
                            document.pdf.pages
                        )
                    elif name == "SBI-CC":
                        cls.audits[name] = cls._sbi_card_audit(
                            document.pdf.pages
                        )
            except Exception as exc:
                cls.errors[name] = type(exc).__name__

    @staticmethod
    def _bank_word_audit(name, pages):
        """Read dated financial columns directly, independently of table parsing."""

        settings = {
            "BOB": (75, "%d-%m-%Y", 300, 390, 490),
            "ICICI": (75, "%d-%m-%Y", 360, 425, 500),
            "HDFC": (100, "%d/%m/%Y", 290, 375, 465),
            "SBI": (60, "%d-%m-%y", 390, 445, 510),
        }
        date_right, date_format, first, second, third = settings[name]
        date_pattern = {
            "BOB": r"\d{2}-\d{2}-\d{4}",
            "ICICI": r"\d{2}-\d{2}-\d{4}",
            "HDFC": r"\d{2}/\d{2}/\d{4}",
            "SBI": r"\d{2}-\d{2}-\d{2}",
        }[name]
        audit = []
        for page in pages:
            text = page.extract_text() or ""
            marker = {
                "BOB": "WITHDRAWAL",
                "ICICI": "PARTICULARS",
                "HDFC": "Txn Date",
                "SBI": "Transaction Reference",
            }[name]
            if marker not in text:
                continue
            words = page.extract_words(x_tolerance=1, y_tolerance=1)
            headers = [
                w
                for w in words
                if w["text"] in {"DATE", "Date", "Txn"}
                and w["x0"] < date_right
            ]
            top = max(w["bottom"] for w in headers)
            for anchor in words:
                if (
                    anchor["x0"] >= date_right
                    or anchor["top"] < top
                    or not re.fullmatch(date_pattern, anchor["text"])
                ):
                    continue
                numbers = [
                    w
                    for w in words
                    if abs(w["top"] - anchor["top"]) < 2
                    and w["x0"] >= first
                    and re.fullmatch(r"\d[\d,]*(?:\.\d{2})?", w["text"])
                ]
                columns = [Decimal(0), Decimal(0), None]
                for word in numbers:
                    column = (
                        0
                        if word["x0"] < second
                        else 1 if word["x0"] < third else 2
                    )
                    columns[column] = Decimal(word["text"].replace(",", ""))
                if not (columns[0] or columns[1]):
                    continue  # Printed opening/closing balances are not movements.
                debit, credit = (
                    (columns[1], columns[0])
                    if name in {"ICICI", "SBI"}
                    else (columns[0], columns[1])
                )
                audit.append(
                    (
                        datetime.strptime(anchor["text"], date_format).date(),
                        debit,
                        credit,
                        columns[2],
                    )
                )
        return audit

    @staticmethod
    def _hdfc_card_audit(pages):
        """Read all dated lines, independent of the HDFC reader's full regex."""

        rows = []
        for page in pages:
            for line in (
                page.extract_text(x_tolerance=1, y_tolerance=3) or ""
            ).splitlines():
                if not re.match(r"\d{2}/\d{2}/\d{4}\|", line):
                    continue
                amount = re.search(r"([\d,]+\.\d{2})(?:\s+\S+)?$", line)
                if amount is None:
                    raise AssertionError("Unreadable HDFC dated amount")
                direction = (
                    "credit"
                    if re.search(r"\+\s*C\s*[\d,]+\.\d{2}", line)
                    else "debit"
                )
                rows.append(
                    (
                        datetime.strptime(line[:10], "%d/%m/%Y").date(),
                        direction,
                        Decimal(amount[1].replace(",", "")),
                    )
                )
        return rows

    @staticmethod
    def _icici_card_audit(pages):
        """Independently decode amount-column glyphs by printed row positions."""

        translation = str.maketrans("QHIJKLMNOP", "0123456789")
        amounts = []
        for page in pages:
            filtered = page.filter(
                lambda obj: obj.get("object_type") != "char"
                or obj.get("fontname") != "VartaSet2"
            )
            lines = (filtered.dedupe_chars().extract_text() or "").splitlines()
            if not lines or not lines[0].startswith("Date SerNo."):
                continue
            rows = {}
            for char in page.chars:
                if char["fontname"] == "VartaSet2" and char["x0"] > 500:
                    rows.setdefault(round(char["top"]), []).append(char)
            for _, chars in sorted(rows.items()):
                encoded = "".join(
                    char["text"]
                    for char in sorted(chars, key=lambda char: char["x0"])
                )
                amounts.append(
                    Decimal(encoded.translate(translation).replace(",", ""))
                )
        return amounts

    def test_icici_card_amounts_match_independent_visible_glyphs(self) -> None:
        actual = [t.amount for t in self.results["ICICI-CC"].transactions]
        self.assertTrue(
            actual == self.audits["ICICI-CC"],
            "ICICI visible-amount comparison failed",
        )

    @staticmethod
    def _sbi_card_audit(pages):
        """Read SBI dates, amount cells, and markers independently from words."""

        audit = []
        for page in pages:
            text = page.extract_text() or ""
            if "Date Transaction Details" not in text:
                continue
            words = page.extract_words(x_tolerance=1, y_tolerance=1)
            header = next(
                w for w in words if w["text"] == "Date" and w["x0"] < 60
            )
            for word in words:
                if (
                    word["x0"] >= 25
                    or word["top"] <= header["bottom"]
                    or not re.fullmatch(r"\d{2}", word["text"])
                ):
                    continue
                row = sorted(
                    (w for w in words if abs(w["top"] - word["top"]) < 1),
                    key=lambda w: w["x0"],
                )
                dates = [w["text"] for w in row if w["x0"] < 60]
                amount = next(
                    w["text"]
                    for w in row
                    if 350 < w["x0"] < 410
                    and re.fullmatch(r"[\d,]+\.\d{2}", w["text"])
                )
                marker = next(
                    w["text"]
                    for w in row
                    if w["x0"] > 410 and w["text"] in {"C", "D"}
                )
                audit.append(
                    (
                        datetime.strptime(" ".join(dates), "%d %b %y").date(),
                        "credit" if marker == "C" else "debit",
                        Decimal(amount.replace(",", "")),
                    )
                )
        return audit

    def test_sbi_card_rows_match_independent_pdf_columns(self) -> None:
        self.assertIn("SBI-CC", self.results, "SBI card extraction failed")
        actual = [
            (t.transaction_date, t.direction, t.amount)
            for t in self.results["SBI-CC"].transactions
        ]
        self.assertTrue(
            actual == self.audits["SBI-CC"],
            "SBI card source column comparison failed",
        )

    def test_all_accessible_formats_and_renamed_documents(self) -> None:
        self.assertFalse(
            self.errors,
            "One or more accessible formats failed; inspect sanitized local diagnostics",
        )
        for name, (key, count) in EXPECTED.items():
            with self.subTest(format=name):
                self.assertIn(
                    name, self.paths, "Expected private statement is missing"
                )
                result = self.results[name]
                self.assertEqual(result.reader_key, key)
                self.assertEqual(len(result.transactions), count)
                self.assertTrue(
                    all(
                        t.description
                        and type(t.transaction_date) is date
                        and isinstance(t.amount, Decimal)
                        and isinstance(t.signed_amount, Decimal)
                        for t in result.transactions
                    )
                )
                self.assertTrue(
                    all(
                        t.signed_amount
                        == (t.amount if t.direction == "debit" else -t.amount)
                        for t in result.transactions
                    )
                )
                json.dumps(result.to_grouped_dict())

    def test_each_bank_row_matches_independent_pdf_columns(self) -> None:
        for name in ("BOB", "HDFC", "ICICI", "SBI"):
            with self.subTest(format=name):
                self.assertIn(name, self.results, "Bank extraction failed")
                transactions = self.results[name].transactions
                audit = self.audits[name]
                self.assertEqual(
                    len(audit),
                    len(transactions),
                    "Independent dated row count differs",
                )
                for index, (transaction, source) in enumerate(
                    zip(transactions, audit)
                ):
                    actual = (
                        transaction.transaction_date,
                        (
                            transaction.amount
                            if transaction.direction == "debit"
                            else Decimal(0)
                        ),
                        (
                            transaction.amount
                            if transaction.direction == "credit"
                            else Decimal(0)
                        ),
                        Decimal(transaction.metadata["balance"]),
                    )
                    self.assertTrue(
                        actual == source,
                        f"Source column comparison failed at row {index + 1}",
                    )

    def test_hdfc_card_rows_match_independent_dated_lines(self) -> None:
        actual = [
            (t.transaction_date, t.direction, t.amount)
            for t in self.results["HDFC-CC"].transactions
        ]
        self.assertTrue(
            actual == self.audits["HDFC-CC"],
            "HDFC card source comparison failed",
        )

    def test_public_api_groups_all_accessible_formats_and_serializes(
        self,
    ) -> None:
        paths = [
            str(self.paths[name]) for name in EXPECTED if name in self.paths
        ]
        try:
            # Lambda has no local config; all password lookups must use env.
            with patch.object(
                Path,
                "read_text",
                side_effect=AssertionError(
                    "Module attempted to read a text configuration file"
                ),
            ):
                output = extract_transactions(paths)
        except Exception as exc:
            self.fail(f"Public extraction failed: {type(exc).__name__}")
        self.assertEqual(set(output), {key for key, _ in EXPECTED.values()})
        for name, (key, count) in EXPECTED.items():
            with self.subTest(format=name):
                self.assertEqual(len(output[key]), count)
                self.assertTrue(
                    all(
                        isinstance(row["amount"], float)
                        and isinstance(row["signed_amount"], float)
                        and isinstance(row["transaction_date"], str)
                        for row in output[key]
                    )
                )
        json.dumps(output, allow_nan=False)

    def test_local_bob_requires_configuration_and_explicit_file_succeeds(
        self,
    ) -> None:
        """Reproduce bare local invocation without assuming env from test setup."""

        locations = [str(self.paths["BOB"])]
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(
                MissingPasswordError, "STATEMENT_PASSWORDS"
            ):
                extract_transactions(locations)
            result = extract_transactions(
                locations,
                config_path=PRIVATE_CONFIG_PATH,
            )
        self.assertEqual(len(result["bob_bank_account"]), EXPECTED["BOB"][1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
