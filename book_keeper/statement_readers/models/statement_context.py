"""Context object passed to statement reader implementations.

Readers receive a context instead of individual arguments so new metadata can
be added without changing every reader method signature.
"""

from __future__ import annotations

from dataclasses import dataclass

from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.pdf.pdf_document import PdfDocument


@dataclass(frozen=True, slots=True)
class StatementContext:
    """Carries document input and opened PDF state for a reader."""

    statement_input: StatementInput
    pdf_document: PdfDocument
    password_provider_key: str | None = None
