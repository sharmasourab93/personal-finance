"""Small layout helpers shared by statement readers."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pdfplumber

from book_keeper.statement_readers.exceptions import ExtractionError
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.utils.dates import parse_date
from book_keeper.statement_readers.utils.money import parse_money

MONEY_PATTERN = r"[\d,]+\.\d{2}"


def document_text(context: StatementContext) -> str:
    """Extract selectable text without depending on source filenames."""

    return "\n".join(
        page.extract_text(x_tolerance=1, y_tolerance=3) or ""
        for page in context.pdf_document.pdf.pages
    )


def require_match(
    pattern: str, text: str, label: str, flags: int = 0
) -> re.Match[str]:
    """Require a structural match with a sanitized diagnostic on failure."""

    match = re.search(pattern, text, flags)
    if match is None:
        raise ExtractionError(f"Missing or invalid {label}")
    return match


def money_cell(value: str | None) -> Decimal:
    """Read a numeric table cell, including blank and zero cells."""

    value = (value or "").strip()
    if value in {"", "-", "--"}:
        return Decimal(0)
    if not re.fullmatch(r"\d[\d,]*(?:\.\d{2})?", value):
        raise ExtractionError("Invalid statement amount cell")
    return parse_money(value)


def balance_cell(value: str) -> Decimal:
    """Interpret a bank balance's optional credit/debit suffix."""

    match = require_match(
        rf"^\s*({MONEY_PATTERN})\s*(Cr|Dr)?\s*$", value, "balance cell", re.I
    )
    amount = parse_money(match.group(1))
    return -amount if (match.group(2) or "").lower() == "dr" else amount


def period_from_text(text: str) -> tuple[date, date] | None:
    """Read an explicit English-month statement period when present."""

    match = re.search(
        r"for the period\s+([A-Za-z]+\s+\d{1,2},\s*\d{4})\s*(?:-|to)\s*([A-Za-z]+\s+\d{1,2},\s*\d{4})",
        text,
        re.I,
    )
    if not match:
        return None
    dates = []
    for part in match.groups():
        part = re.sub(r"\s+", " ", part)
        for date_format in ("%B %d, %Y", "%b %d, %Y"):
            try:
                dates.append(parse_date(part, date_format))
                break
            except ValueError:
                continue
        else:
            raise ExtractionError("Invalid statement period")
    return dates[0], dates[1]


def column_text(
    page: pdfplumber.page.Page,
    left: float,
    top: float,
    right: float,
    bottom: float,
) -> str:
    """Read a bounded column without including neighboring cells."""

    return (
        page.crop((left, top, right, bottom)).extract_text(
            x_tolerance=1, y_tolerance=3
        )
        or ""
    )


def ruled_bank_rows(
    page: pdfplumber.page.Page,
    narration_header: str,
) -> list[list[str]]:
    """Recover rows from bank columns even when alternating borders are absent.

    Date cells anchor each row; the printed cell edges delimit multiline
    narration. Header cell geometry supplies column boundaries, not filenames.
    """

    header = None
    for table in page.find_tables():
        for index, values in enumerate(table.extract()):
            if values and values[0] == "DATE" and narration_header in values:
                header = table.rows[index]
                break
        if header is not None:
            break
    if header is None:
        return []
    cells = [cell for cell in header.cells if cell is not None]
    if len(header.cells) != 6 or len(cells) != 6:
        raise ExtractionError("Unsupported bank table columns")
    left, _, right, header_bottom = cells[0]
    # ICICI references can touch the date. Find a row from the date prefix
    # only if the word crosses the column boundary. Read both cells below
    # from their original bounds so a joined reference never becomes a date.
    anchors = []
    for word in page.extract_words(x_tolerance=1, y_tolerance=1):
        if not left <= word["x0"] < right or word["top"] <= header_bottom:
            continue
        date_prefix = re.match(r"\d{2}-\d{2}-\d{4}", word["text"])
        if not date_prefix:
            continue
        joined = date_prefix.end() < len(word["text"])
        if joined and (
            narration_header != "PARTICULARS" or word["x1"] <= right
        ):
            continue
        anchors.append((word, date_prefix[0] if joined else None))
    edges = sorted(
        {
            edge["top"]
            for edge in page.horizontal_edges
            if abs(edge["x0"] - left) < 2 and edge["top"] >= header_bottom - 1
        }
    )
    rows = []
    for anchor, joined_date in anchors:
        center = (anchor["top"] + anchor["bottom"]) / 2
        before = [edge for edge in edges if edge < center]
        after = [edge for edge in edges if edge > center]
        if not before:
            raise ExtractionError("Missing bank row boundary")
        top = max(before)
        bottom = min(after) if after else page.height
        # BOB omits the bottom rule of the final unshaded transaction row.
        if bottom - center > 40:
            bottom = anchor["bottom"] + 12
        row = [
            column_text(page, cell[0] + 0.5, top, cell[2] - 0.5, bottom)
            for cell in cells
        ]
        if joined_date and row[0].strip() != joined_date:
            raise ExtractionError("Ambiguous ICICI date and reference cells")
        rows.append(row)
    return rows
