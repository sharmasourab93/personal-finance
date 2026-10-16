"""Opened PDF wrapper with deterministic close behavior."""

from __future__ import annotations

from dataclasses import dataclass
from types import TracebackType

import pdfplumber


@dataclass(slots=True)
class PdfDocument:
    """Wraps an opened pdfplumber document and selected password key."""

    pdf: pdfplumber.PDF
    password_provider_key: str | None = None

    def __enter__(self) -> "PdfDocument":
        """Return this document for context manager usage."""

        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the underlying PDF when the context exits."""

        del exc_type, exc_value, traceback
        self.close()

    def close(self) -> None:
        """Close the underlying pdfplumber document."""

        self.pdf.close()
