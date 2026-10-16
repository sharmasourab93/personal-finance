"""ICICI credit card statement reader.

Algorithm:
1. Detect ICICI credit card statements from text and filename markers.
2. Extract metadata text after removing the custom visible amount font layer.
3. Decode visible amount glyphs from the ICICI ``VartaSet2`` font.
4. Align decoded visible amounts with parsed transaction metadata rows.
5. Validate reward points against the statement summary when available.
"""

from __future__ import annotations

import re
from typing import Any

import pdfplumber

from book_keeper.statement_readers.exceptions import (
    ExtractionError,
    StatementValidationError,
)
from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.utils.dates import parse_date
from book_keeper.statement_readers.utils.money import (
    parse_money,
    signed_amount,
)
from book_keeper.statement_readers.utils.text import (
    clean_description,
    clean_spaces,
    first_match,
)


class IciciCreditCardReader:
    """Extracts transactions from ICICI credit card statements."""

    _reader_key = "icici_credit_card"
    _institution = "ICICI"
    _source_type = "credit_card"
    _currency = "INR"

    _transaction_pattern = re.compile(
        r"^(?P<date>\d{2}/\d{2}/\d{4})\s+"
        r"(?P<serial_number>\d{8,})\s+"
        r"(?P<description>.+?)\s+"
        r"(?P<reward_points>-?\d+)\s+"
        r"(?P<hidden_amount>[\d,]+\.\d{2})"
        r"(?:\s+(?P<credit>CR))?$"
    )
    _card_pattern = re.compile(r"^\d{4}X+\d{4}$")
    _visible_amount_translation = str.maketrans(
        {
            "Q": "0",
            "H": "1",
            "I": "2",
            "J": "3",
            "K": "4",
            "L": "5",
            "M": "6",
            "N": "7",
            "O": "8",
            "P": "9",
        }
    )

    @property
    def reader_key(self) -> str:
        """Return the stable output grouping key."""

        return self._reader_key

    def can_read(self, context: StatementContext) -> bool:
        """Return whether the PDF has ICICI credit card markers."""

        first_pages_text = "\n".join(
            self._metadata_text(page)
            for page in context.pdf_document.pdf.pages[:3]
        )

        return (
            "icici bank" in first_pages_text.lower()
            and "credit card" in first_pages_text.lower()
            and "reward points" in first_pages_text.lower()
            and "serno." in first_pages_text.lower()
        )

    def read(self, context: StatementContext) -> StatementResult:
        """Extract canonical transactions from the ICICI statement."""

        all_text = "\n".join(
            self._metadata_text(page)
            for page in context.pdf_document.pdf.pages
        )
        account_identifier = first_match(
            r"^(6529X+\d{4})_",
            context.statement_input.file_name,
        ) or first_match(r"\b(6529X+\d{4})\b", all_text)

        transactions = self._extract_transactions(
            context=context,
            account_identifier=account_identifier,
        )
        rewards_summary = self._parse_rewards(all_text)

        # Reward totals are available in this ICICI format, so mismatches are
        # treated as unsafe extraction instead of a warning.
        self._validate_rewards(transactions, rewards_summary)

        return StatementResult(
            reader_key=self.reader_key,
            institution=self._institution,
            source_type=self._source_type,
            source_uri=context.statement_input.source_uri,
            account_identifier=account_identifier,
            transactions=transactions,
            metadata={"rewards_summary": rewards_summary},
        )

    def _extract_transactions(
        self,
        context: StatementContext,
        account_identifier: str | None,
    ) -> list[FinancialTransaction]:
        """Extract all ICICI transaction rows across transaction pages."""

        rows: list[dict[str, Any]] = []
        active_card_number = account_identifier
        sequence = 0

        for page_number, page in enumerate(
            context.pdf_document.pdf.pages, start=1
        ):
            text = self._metadata_text(page)
            if not self._is_primary_transaction_page(text):
                continue

            visible_amounts = self._visible_amounts(page)
            amount_index = 0
            in_transaction_section = False
            last_row: dict[str, Any] | None = None

            for line in text.splitlines():
                line = clean_spaces(line)
                if not line:
                    continue

                if line.startswith("Date SerNo."):
                    in_transaction_section = True
                    continue
                if not in_transaction_section:
                    continue
                if self._card_pattern.fullmatch(line):
                    active_card_number = line
                    last_row = None
                    continue
                if self._is_section_end(line):
                    in_transaction_section = False
                    last_row = None
                    continue
                if self._is_noise(line):
                    continue

                match = self._transaction_pattern.match(line)
                if match:
                    if amount_index >= len(visible_amounts):
                        raise ExtractionError(
                            "ICICI visible amount count is lower than parsed "
                            f"rows on page {page_number}"
                        )

                    amount_text = visible_amounts[amount_index]
                    amount_index += 1
                    sequence += 1

                    row = self._build_row(
                        context=context,
                        match=match,
                        account_identifier=active_card_number,
                        amount_text=amount_text,
                        page_number=page_number,
                        sequence=sequence,
                    )
                    rows.append(row)
                    last_row = row
                    continue

                if (
                    last_row is not None
                    and self._looks_like_description_continuation(line)
                ):
                    last_row["description"] = clean_description(
                        f"{last_row['description']} {line}"
                    )

            if amount_index != len(visible_amounts):
                raise ExtractionError(
                    f"Parsed {amount_index} ICICI rows but found "
                    f"{len(visible_amounts)} visible amounts on page {page_number}"
                )

        return [
            self._row_to_transaction(row) for row in self._dedupe_rows(rows)
        ]

    def _build_row(
        self,
        context: StatementContext,
        match: re.Match[str],
        account_identifier: str | None,
        amount_text: str,
        page_number: int,
        sequence: int,
    ) -> dict[str, Any]:
        """Build an intermediate ICICI transaction row."""

        amount = parse_money(amount_text)
        direction = "credit" if match.group("credit") else "debit"

        return {
            "source_uri": context.statement_input.source_uri,
            "account_identifier": account_identifier,
            "transaction_date": parse_date(match.group("date")),
            "description": clean_description(match.group("description")),
            "amount": amount,
            "direction": direction,
            "signed_amount": signed_amount(amount, direction),
            "reward_points": int(match.group("reward_points")),
            "reference_number": match.group("serial_number"),
            "page_number": page_number,
            "sequence": sequence,
        }

    def _row_to_transaction(self, row: dict[str, Any]) -> FinancialTransaction:
        """Convert an intermediate ICICI row into the canonical model."""

        return FinancialTransaction(
            source_uri=row["source_uri"],
            source_type=self._source_type,
            institution=self._institution,
            institution_key=self.reader_key,
            account_identifier=row["account_identifier"],
            transaction_date=row["transaction_date"],
            description=row["description"],
            amount=row["amount"],
            currency=self._currency,
            direction=row["direction"],
            signed_amount=row["signed_amount"],
            reward_points=row["reward_points"],
            reference_number=row["reference_number"],
            metadata={"page_number": row["page_number"]},
        )

    def _metadata_text(self, page: pdfplumber.page.Page) -> str:
        """Return ICICI text after removing visible amount glyphs."""

        # ICICI overlays visible amount glyphs with a custom font. Removing that
        # layer gives stable date, serial, description, and reward-point text.
        filtered = page.filter(
            lambda obj: obj.get("object_type") != "char"
            or obj.get("fontname") != "VartaSet2"
        )
        return (
            filtered.dedupe_chars(tolerance=1).extract_text(
                x_tolerance=1, y_tolerance=3
            )
            or ""
        )

    def _visible_amounts(self, page: pdfplumber.page.Page) -> list[str]:
        """Decode visible ICICI amounts from the custom font layer."""

        groups: list[dict[str, Any]] = []
        chars = [
            char
            for char in page.chars
            if char.get("fontname") == "VartaSet2" and char["x0"] > 500
        ]

        # Group visible amount glyphs by row using close vertical coordinates.
        for char in sorted(chars, key=lambda item: (item["top"], item["x0"])):
            for group in groups:
                if abs(float(group["top"]) - char["top"]) < 2:
                    group["chars"].append(char)
                    break
            else:
                groups.append({"top": char["top"], "chars": [char]})

        amount_texts: list[str] = []
        for group in groups:
            encoded = "".join(
                char["text"]
                for char in sorted(group["chars"], key=lambda item: item["x0"])
            )
            amount_texts.append(self._decode_visible_amount(encoded))

        return amount_texts

    def _decode_visible_amount(self, value: str) -> str:
        """Translate ICICI custom glyph text into visible digits."""

        return value.translate(self._visible_amount_translation)

    def _parse_rewards(self, text: str) -> dict[str, int]:
        """Parse ICICI statement-level reward metadata."""

        rewards: dict[str, int] = {}
        total_match = re.search(r"Total Points earned\*?\s+([\d,]+)", text)
        if total_match:
            rewards["total_points_earned"] = self._parse_int(
                total_match.group(1)
            )

        ishop_match = re.search(r"Points earned on iShop\s+([\d,]+)", text)
        if ishop_match:
            rewards["points_earned_on_ishop"] = self._parse_int(
                ishop_match.group(1)
            )

        return rewards

    def _validate_rewards(
        self,
        transactions: list[FinancialTransaction],
        rewards_summary: dict[str, int],
    ) -> None:
        """Validate row-level reward points against the statement summary."""

        expected = rewards_summary.get("total_points_earned")
        if expected is None:
            return

        actual = sum(
            transaction.reward_points or 0 for transaction in transactions
        )
        if actual != expected:
            raise StatementValidationError(
                "ICICI reward point total mismatch: "
                f"expected {expected}, extracted {actual}"
            )

    def _dedupe_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Deduplicate preview and repeated rows by reference number."""

        by_reference: dict[str, dict[str, Any]] = {}

        for row in rows:
            reference_number = row["reference_number"]
            existing = by_reference.get(reference_number)
            if existing is None:
                by_reference[reference_number] = row
                continue

            # Keep the row with richer description text when duplicates appear.
            if len(row["description"]) >= len(existing["description"]):
                by_reference[reference_number] = row

        return sorted(
            by_reference.values(),
            key=lambda row: int(row["sequence"]),
        )

    def _is_primary_transaction_page(self, text: str) -> bool:
        """Return whether a page begins with the transaction table header."""

        lines = [
            clean_spaces(line)
            for line in text.splitlines()
            if clean_spaces(line)
        ]
        return bool(lines) and lines[0].startswith("Date SerNo.")

    def _is_section_end(self, line: str) -> bool:
        """Return whether a line marks the end of transaction rows."""

        return (
            line.startswith("ICICl Bank Rewards")
            or line.startswith("ICICI Bank Rewards")
            or line.startswith("IMPORTANT MESSAGES")
            or line.startswith("MOST IMPORTANT TERMS")
            or line.startswith("GREAT OFFERS")
            or line.startswith("## International")
            or line.startswith("## IInntteerr")
        )

    def _is_noise(self, line: str) -> bool:
        """Return whether a line is table noise rather than a transaction."""

        return (
            bool(re.fullmatch(r"\d{5}/\d{5}", line))
            or line.startswith("Page ")
            or line.startswith("SPENDS OVERVIEW")
            or line.startswith("Apparel/Grocery")
            or line
            in {
                "Points amount",
                "Reward Points Intl.## amount AAmmoouunntt ((iinn``)",
            }
        )

    def _looks_like_description_continuation(self, line: str) -> bool:
        """Return whether a line continues the previous description."""

        if re.match(r"^\d{2}/\d{2}/\d{4}\b", line):
            return False
        if self._is_noise(line) or self._is_section_end(line):
            return False

        return any(char.isalpha() for char in line)

    @staticmethod
    def _parse_int(value: str) -> int:
        """Parse an integer that may contain thousands separators."""

        return int(value.replace(",", "").strip())
