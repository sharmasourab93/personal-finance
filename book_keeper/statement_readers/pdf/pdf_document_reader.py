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
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.utils.exceptions import PdfminerException

from book_keeper.statement_readers.exceptions import (
    DocumentReadError,
    IncorrectPasswordError,
    MissingPasswordError,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.passwords.password_candidate import (
    PasswordCandidate,
)
from book_keeper.statement_readers.pdf.pdf_document import PdfDocument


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
            except PdfminerException as exc:
                # pdfplumber wraps pdfminer's exception in its arguments.
                # Syntax/decryption support errors are not wrong passwords.
                password_error = next(
                    (
                        arg
                        for arg in exc.args
                        if isinstance(arg, PDFPasswordIncorrect)
                    ),
                    None,
                )
                if password_error is None:
                    raise DocumentReadError(
                        "Could not open PDF statement"
                    ) from exc
                last_password_error = password_error
                continue
            except Exception as exc:
                raise DocumentReadError(
                    "Could not open PDF statement"
                ) from exc

        if attempted_password:
            raise IncorrectPasswordError(
                "No supplied password could open the encrypted PDF"
            ) from last_password_error

        raise MissingPasswordError(
            "Encrypted PDF requires a password, but no non-empty password "
            "candidates were supplied. Set STATEMENT_PASSWORDS to the JSON "
            "password dictionary, or pass passwords= or config_path= to "
            "extract_transactions()."
        ) from last_password_error
