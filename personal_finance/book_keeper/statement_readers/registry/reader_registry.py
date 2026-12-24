"""Registry that selects the exact statement reader.

The registry implements fail-closed routing. It must find exactly one matching
reader; zero matches and multiple matches are both unsafe.
"""

from __future__ import annotations

import re

from book_keeper.statement_readers.exceptions import (
    AccountOpeningFormError,
    AmbiguousStatementReaderError,
    EmiScheduleError,
    EmploymentDocumentError,
    InterestCertificateError,
    UnsupportedStatementError,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.readers.statement_reader import (
    StatementReader,
)


class ReaderRegistry:
    """Selects one reader for an opened statement PDF."""

    def __init__(self, readers: list[StatementReader]) -> None:
        """Create a registry with known reader implementations."""

        self._readers = readers

    def resolve(self, context: StatementContext) -> StatementReader:
        """Return the only reader that claims the statement."""

        matches = [
            reader for reader in self._readers if reader.can_read(context)
        ]

        if not matches:
            raise self._unsupported(context)

        if len(matches) > 1:
            keys = ", ".join(reader.reader_key for reader in matches)
            raise AmbiguousStatementReaderError(
                f"Multiple readers matched statement: {keys}"
            )

        return matches[0]

    @staticmethod
    def _unsupported(context: StatementContext) -> UnsupportedStatementError:
        """Classify only unmatched PDFs, without using or logging filenames."""

        text = " ".join(
            page.extract_text(x_tolerance=1, y_tolerance=3) or ""
            for page in context.pdf_document.pdf.pages[:3]
        )
        compact = re.sub(r"[^A-Z]", "", text.upper())
        if all(
            marker in compact
            for marker in (
                "ICICIBANK",
                "CUSTOMERRELATIONSHIPFORM",
                "ACCOUNTOPENING",
            )
        ):
            return AccountOpeningFormError("Unsupported account opening form")
        if all(
            marker in compact
            for marker in ("TERMSOFEMPLOYMENT", "COMPENSATION", "SALARY")
        ):
            return EmploymentDocumentError("Unsupported employment document")
        if all(
            marker in compact
            for marker in (
                "CERTIFY",
                "INTEREST",
                "TAXDEDUCTED",
                "FINANCIALYEAR",
                "DEPOSITS",
            )
        ):
            return InterestCertificateError("Unsupported interest certificate")
        if all(
            marker in compact
            for marker in (
                "SBICARD",
                "AMORTIZATION",
                "SCHEDULE",
                "EMI",
                "PRINCIPAL",
                "TENURE",
            )
        ):
            return EmiScheduleError("Unsupported EMI schedule")
        return UnsupportedStatementError("No supported statement reader found")
