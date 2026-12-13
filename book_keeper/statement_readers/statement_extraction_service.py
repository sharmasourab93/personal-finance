"""Application service for financial statement extraction.

Algorithm:
1. Validate incoming location strings.
2. Read each document through the configured storage factory.
3. Resolve password candidates without exposing secrets.
4. Open the PDF through the PDF adapter.
5. Select exactly one reader through the registry.
6. Return transactions grouped by the reader key.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from book_keeper.statement_readers.exceptions import (
    DocumentReadError,
    InputLocationError,
    StatementValidationError,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_result import StatementResult
from book_keeper.statement_readers.passwords.password_provider import (
    PasswordProvider,
)
from book_keeper.statement_readers.passwords.password_request import (
    PasswordRequest,
)
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)
from book_keeper.statement_readers.registry.reader_registry import (
    ReaderRegistry,
)
from book_keeper.statement_readers.storage.document_store_factory import (
    DocumentStoreFactory,
)


class StatementExtractionService:
    """Coordinates storage, password resolution, PDF reading, and parsing."""

    def __init__(
        self,
        document_store_factory: DocumentStoreFactory,
        password_provider: PasswordProvider,
        pdf_document_reader: PdfDocumentReader,
        reader_registry: ReaderRegistry,
    ) -> None:
        """Create the service from replaceable dependencies."""

        self._document_store_factory = document_store_factory
        self._password_provider = password_provider
        self._pdf_document_reader = pdf_document_reader
        self._reader_registry = reader_registry

    def extract_many(
        self, locations: list[str]
    ) -> dict[str, list[dict[str, Any]]]:
        """Extract grouped canonical transactions from all locations."""

        self._validate_locations(locations)
        grouped_transactions: dict[str, list[dict[str, Any]]] = defaultdict(
            list
        )

        for location in locations:
            result = self._extract_statement(location)
            grouped_transactions[result.reader_key].extend(
                transaction.to_dict() for transaction in result.transactions
            )

        return dict(grouped_transactions)

    def extract_statement(
        self, location: str, *, version_id: str
    ) -> StatementResult:
        """Extract an S3 revision with its typed transaction values."""
        self._validate_locations([location])
        return self._extract_statement(location, version_id=version_id)

    def _extract_statement(
        self, location: str, *, version_id: str | None = None
    ) -> StatementResult:
        if version_id is None:
            statement_input = self._document_store_factory.read(location)
        else:
            statement_input = self._document_store_factory.read(
                location, version_id=version_id
            )
        self._validate_statement_input(location, statement_input.content)
        request = PasswordRequest(statement_input=statement_input)
        password_candidates = self._password_provider.get_password_candidates(request)

        with self._pdf_document_reader.open(
            statement_input=statement_input,
            password_candidates=password_candidates,
        ) as pdf_document:
            context = StatementContext(
                statement_input=statement_input,
                pdf_document=pdf_document,
                password_provider_key=pdf_document.password_provider_key,
            )
            result = self._reader_registry.resolve(context).read(context)
            self._validate_result(
                result.reader_key,
                result.transactions,
                validated_empty=result.metadata.get("validated_empty") is True,
            )
        return result

    def _validate_locations(self, locations: list[str]) -> None:
        """Validate the top-level API input."""

        if not locations:
            raise InputLocationError(
                "At least one statement location is required"
            )

        for location in locations:
            if not isinstance(location, str) or not location.strip():
                raise InputLocationError(
                    "Statement locations must be non-empty strings"
                )

            if not location.lower().endswith(".pdf"):
                raise InputLocationError(
                    f"Only PDF statement locations are supported: {location}"
                )

    def _validate_statement_input(self, location: str, content: bytes) -> None:
        """Validate fetched statement bytes before PDF parsing."""

        if not content:
            raise DocumentReadError(f"Statement document is empty: {location}")

    def _validate_result(
        self,
        reader_key: str,
        transactions: list[object],
        validated_empty: bool = False,
    ) -> None:
        """Validate that a reader produced usable transaction output."""

        if not transactions and not validated_empty:
            raise StatementValidationError(
                f"Reader produced no transactions: {reader_key}"
            )
