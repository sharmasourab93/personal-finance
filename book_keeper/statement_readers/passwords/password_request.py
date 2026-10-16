"""Password lookup request model.

Password providers use this lightweight model before the PDF is opened. It
contains source hints only and deliberately excludes parsed statement data.
"""

from __future__ import annotations

from dataclasses import dataclass

from book_keeper.statement_readers.models.statement_input import StatementInput


@dataclass(frozen=True, slots=True)
class PasswordRequest:
    """Carries source metadata needed to resolve password candidates."""

    statement_input: StatementInput

    @property
    def source_uri(self) -> str:
        """Return the original source URI."""

        return self.statement_input.source_uri

    @property
    def file_name(self) -> str:
        """Return the source file name."""

        return self.statement_input.file_name
