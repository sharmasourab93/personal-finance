"""Public API for extracting financial transactions from statement PDFs.

The API builds a default service for local usage. Advanced callers can inject a
custom ``StatementExtractionService`` configured with AWS providers or custom
readers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from statement_readers.passwords.composite_password_provider import (
    CompositePasswordProvider,
)
from statement_readers.passwords.local_config_password_provider import (
    LocalConfigPasswordProvider,
)
from statement_readers.pdf.pdf_document_reader import PdfDocumentReader
from statement_readers.readers.credit_cards import (
    HdfcCreditCardReader,
    IciciCreditCardReader,
)
from statement_readers.registry.reader_registry import ReaderRegistry
from statement_readers.statement_extraction_service import StatementExtractionService
from statement_readers.storage import (
    DocumentStoreFactory,
    LocalDocumentStore,
    S3DocumentStore,
)


def extract_transactions(locations: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Extract transactions using the default local-first configuration."""

    return build_default_service().extract_many(locations)


def build_default_service(
    config_path: str | Path | None = None,
) -> StatementExtractionService:
    """Build the default extraction service for local execution."""

    resolved_config_path = (
        Path(config_path)
        if config_path is not None
        else Path(__file__).with_name("config.json")
    )

    document_store_factory = DocumentStoreFactory(
        stores=[
            S3DocumentStore(),
            LocalDocumentStore(),
        ]
    )
    password_provider = CompositePasswordProvider(
        providers=[
            LocalConfigPasswordProvider(resolved_config_path),
        ]
    )
    reader_registry = ReaderRegistry(
        readers=[
            HdfcCreditCardReader(),
            IciciCreditCardReader(),
        ]
    )

    return StatementExtractionService(
        document_store_factory=document_store_factory,
        password_provider=password_provider,
        pdf_document_reader=PdfDocumentReader(),
        reader_registry=reader_registry,
    )
