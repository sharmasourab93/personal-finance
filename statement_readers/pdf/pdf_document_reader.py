"""Encrypted PDF opener used by the extraction service.

Algorithm:
1. Try opening the PDF without a password first.
2. If that fails, try ordered password candidates.
3. Return the first successfully opened document.
4. If every candidate fails, raise a sanitized password exception.
"""

from __future__ import annotations

from io import BytesIO

import pdfplumber
from pdfplumber.utils.exceptions import PdfminerException
from pdfminer.pdfdocument import PDFPasswordIncorrect

from statement_readers.exceptions import DocumentReadError, IncorrectPasswordError
from statement_readers.models.statement_input import StatementInput
from statement_readers.passwords.password_candidate import PasswordCandidate
from statement_readers.pdf.pdf_document import PdfDocument


class PdfDocumentReader:
    """Opens statement PDFs from bytes with candidate passwords."""

    def open(
        self,
        statement_input: StatementInput,
        password_candidates: list[PasswordCandidate],
    ) -> PdfDocument:
        """Open a PDF using the first valid password candidate."""

        # Try unencrypted PDFs first. This keeps password providers optional for
        # statements that do not need a password.
        candidate_sequence: list[PasswordCandidate | None] = [None]
        candidate_sequence.extend(password_candidates)

        attempted_password = False
        last_password_error: PDFPasswordIncorrect | None = None

        for candidate in candidate_sequence:
            password = candidate.secret if candidate else None
            provider_key = candidate.provider_key if candidate else None
            attempted_password = attempted_password or bool(password)

            try:
                pdf = pdfplumber.open(
                    BytesIO(statement_input.content),
                    password=password,
                )
                return PdfDocument(
                    pdf=pdf,
                    password_provider_key=provider_key,
                )
            except PDFPasswordIncorrect as exc:
                last_password_error = exc
                continue
            except PdfminerException:
                last_password_error = PDFPasswordIncorrect()
                continue
            except Exception as exc:
                raise DocumentReadError(
                    f"Could not open PDF statement: {statement_input.source_uri}"
                ) from exc

        if attempted_password:
            raise IncorrectPasswordError(
                f"No configured password could open PDF: "
                f"{statement_input.source_uri}"
            ) from last_password_error

        raise IncorrectPasswordError(
            f"PDF requires a password: {statement_input.source_uri}"
        ) from last_password_error
