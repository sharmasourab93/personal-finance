"""ICICI credit card statement reader.

Algorithm:
1. Detect ICICI credit card statements from text and filename markers.
2. Extract metadata text after removing the custom visible amount font layer.
3. Separate first-page postings from the spending chart when applicable.
4. Align printed amounts (plain or custom glyphs) with transaction rows.
5. Reconcile statement totals and check reward points.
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
    _translations = {
        "VartaSet2": str.maketrans("QHIJKLMNOP", "0123456789"),
        "VartaSet3": str.maketrans("ARSTUVWXYZ", "0123456789"),
        "VartaSet4": str.maketrans("KBCDEFGHIJ", "0123456789"),
    }
    _summary_header = (
        "Previous Balance Purchases / Charges Cash Advances Payments / Credits"
    )

    _limit_pattern = re.compile(
        r"^Credit Limit \(Including cash\) Available Credit \(Including cash\) "
        r"Cash Limit Available Cash\n(?:[^\n]*\n)?"
        r"[^\n\d]*(?P<limit>[\d,]+\.\d{2})(?: \x60?-?[\d,]+\.\d{2}){3}$",
        re.M,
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

        pages = context.pdf_document.pdf.pages
        texts = [self._metadata_text(page) for page in pages]
        all_text = "\n".join(texts)
        account_identifier = first_match(
            r"^(6529X+\d{4})_",
            context.statement_input.file_name,
        ) or first_match(r"\b(6529X+\d{4})\b", all_text)

        # VartaSet2 repeats the cover preview on the following pages. In the
        # other two layouts the cover contains the first real postings.
        split_table = bool(
            re.search(r"SPENDS [^\n]*Date SerNo\.", texts[0])
        ) and not any(c.get("fontname") == "VartaSet2" for c in pages[0].chars)
        tables = list(pages)
        totals = {}
        if split_table:
            totals = self._printed_totals(pages[0], texts[0])
            # The right column starts after the chart. Stop above the
            # payment instructions and exclude the summary amounts above.
            tables[0] = pages[0].crop((200, 365, 590, 625))
            texts[0] = self._metadata_text(tables[0])
            if not self._is_primary_transaction_page(texts[0]):
                raise ExtractionError(
                    "Missing ICICI first-page transaction table"
                )

        transactions = self._extract_transactions(
            context=context,
            account_identifier=account_identifier,
            tables=tables,
            texts=texts,
            split_table=split_table,
        )
        rewards_summary = self._parse_rewards(all_text)
        limit = self._credit_limit(pages[0])
        for direction in ("debit", "credit"):
            key = f"reported_{direction}_total"
            if key in totals and sum(
                t.amount for t in transactions if t.direction == direction
            ) != parse_money(totals[key]):
                raise StatementValidationError(
                    "ICICI transaction totals mismatch"
                )
        self._validate_rewards(
            transactions, rewards_summary, tables if totals else None
        )

        return StatementResult(
            reader_key=self.reader_key,
            institution=self._institution,
            source_type=self._source_type,
            source_uri=context.statement_input.source_uri,
            account_identifier=account_identifier,
            transactions=transactions,
            metadata={
                "rewards_summary": rewards_summary,
                **totals,
                **({"credit_limit": limit} if limit else {}),
            },
        )

    def _credit_limit(self, page: pdfplumber.page.Page) -> str | None:
        """Read the printed limit, unless a visible layer covers it.

        It is not part of the totals, so a statement without it is still valid.
        """
        visible = page.extract_text(x_tolerance=1, y_tolerance=3) or ""
        found = [
            self._limit_pattern.search(text)
            for text in (self._metadata_text(page), visible)
        ]
        if None in found or found[0]["limit"] != found[1]["limit"]:
            return None
        return str(parse_money(found[0]["limit"]))

    def _printed_totals(
        self, page: pdfplumber.page.Page, text: str
    ) -> dict[str, str]:
        """Use the visible summary layer when the bank overlays the figures."""
        _, header, tail = text.partition(self._summary_header)
        if not header or not tail.strip():
            raise ExtractionError("Missing ICICI account summary")
        line = tail.strip().splitlines()[0].replace("\x60", "")
        if any(c.get("fontname") == "VartaSet3_SemiBold" for c in page.chars):
            summary = page.filter(
                lambda c: c.get("fontname") == "VartaSet3_SemiBold"
                and 275 < c["top"] < 310
            )
            line = summary.extract_text(
                x_tolerance=1, y_tolerance=3
            ).translate(self._translations["VartaSet3"])
        cells = line.split()
        if len(cells) != 4 or not all(
            re.fullmatch(r"[\d,]+\.\d{2}", cell) for cell in cells
        ):
            raise ExtractionError("Invalid ICICI account summary")
        _, purchases, cash, payments = map(parse_money, cells)
        return {
            "reported_debit_total": str(purchases + cash),
            "reported_credit_total": str(payments),
        }

    def _extract_transactions(
        self,
        context: StatementContext,
        account_identifier: str | None,
        tables: list[pdfplumber.page.Page],
        texts: list[str],
        split_table: bool,
    ) -> list[FinancialTransaction]:
        """Extract all ICICI transaction rows across transaction pages."""

        rows: list[dict[str, Any]] = []
        active_card_number = account_identifier

        for page_number, (page, text) in enumerate(zip(tables, texts), 1):
            if not self._is_primary_transaction_page(text):
                continue

            visible_amounts = self._visible_amounts(page)
            plain = split_table and not any(
                c.get("fontname", "").startswith("Varta") for c in page.chars
            )
            if plain:
                visible_amounts = [
                    w["text"]
                    for w in page.extract_words(x_tolerance=1, y_tolerance=3)
                    if w["x0"] > 500
                    and re.fullmatch(r"[\d,]+\.\d{2}", w["text"])
                ]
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
                    if plain and amount_text != match["hidden_amount"]:
                        raise ExtractionError("Misaligned ICICI amount column")
                    amount_index += 1

                    row = self._build_row(
                        context=context,
                        match=match,
                        account_identifier=active_card_number,
                        amount_text=amount_text,
                        page_number=page_number,
                    )
                    rows.append(row)
                    last_row = row
                    continue

                if re.match(r"^\d{2}/\d{2}/\d{4}\b", line):
                    raise ExtractionError("Unrecognized ICICI transaction row")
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

        # Each printed row has its own amount. Purchases and reversals can
        # share a serial number, and identical charges can occur twice.
        return [self._row_to_transaction(row) for row in rows]

    def _build_row(
        self,
        context: StatementContext,
        match: re.Match[str],
        account_identifier: str | None,
        amount_text: str,
        page_number: int,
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

    @staticmethod
    def _metadata_page(page: pdfplumber.page.Page) -> pdfplumber.page.Page:
        """Isolate the text layer before reading lines or positioned cells."""

        # ICICI overlays visible amount glyphs with a custom font. Removing that
        # layer gives stable date, serial, description, and reward-point text.
        filtered = page.filter(
            lambda obj: obj.get("object_type") != "char"
            or not obj.get("fontname", "").startswith("VartaSet")
        )
        return filtered.dedupe_chars(tolerance=1)

    def _metadata_text(self, page: pdfplumber.page.Page) -> str:
        """Return ICICI text after removing visible amount glyphs."""
        return (
            self._metadata_page(page).extract_text(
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
            if char.get("fontname") in self._translations and char["x0"] > 500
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
            fonts = {c["fontname"] for c in group["chars"]}
            if len(fonts) != 1:
                raise ExtractionError("Mixed ICICI amount fonts")
            amount = encoded.translate(self._translations[fonts.pop()])
            if not re.fullmatch(r"[\d,]+\.\d{2}", amount):
                raise ExtractionError("Invalid ICICI amount glyphs")
            amount_texts.append(amount)

        return amount_texts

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
        reconciled_tables: list[pdfplumber.page.Page] | None = None,
    ) -> None:
        """Validate row-level reward points against the statement summary."""

        expected = rewards_summary.get("total_points_earned")
        if expected is None:
            return

        actual = sum(
            transaction.reward_points or 0 for transaction in transactions
        )
        if actual == expected:
            return
        if not reconciled_tables or actual > expected:
            raise StatementValidationError("ICICI reward point total mismatch")
        # A statement can report additional points without a matching posting.
        # Require independently positioned cells for every row on every page.
        for number, page in enumerate(reconciled_tables, 1):
            points = [
                t.reward_points
                for t in transactions
                if t.metadata["page_number"] == number
            ]
            if not points:
                continue
            left, right = (451, 461) if number == 1 else (402, 415)
            printed = [
                int(w["text"])
                for w in self._metadata_page(page).extract_words(
                    x_tolerance=1, y_tolerance=3
                )
                if left <= w["x1"] <= right
                and re.fullmatch(r"-?\d+", w["text"])
            ]
            if printed != points:
                raise StatementValidationError("ICICI reward column mismatch")
        rewards_summary["transaction_points"] = actual
        rewards_summary["unallocated_points"] = expected - actual

    def _is_primary_transaction_page(self, text: str) -> bool:
        """Allow pagination above the table but exclude summary previews."""

        for line in text.splitlines():
            line = clean_spaces(line)
            if not line or re.fullmatch(
                r"(?:Page )?\d+(?:\s*(?:of|/)\s*\d+)?", line, re.IGNORECASE
            ):
                continue
            return line.startswith("Date SerNo.")
        return False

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
