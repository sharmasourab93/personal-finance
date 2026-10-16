"""Public API for extracting financial transactions from statement PDFs.

The API reads a JSON password dictionary from the environment by default.
Local callers can explicitly supply a config path or an in-memory dictionary.
Advanced callers can inject a
custom ``StatementExtractionService`` configured with AWS providers or custom
readers.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from book_keeper.statement_readers.exceptions import DocumentReadError
from book_keeper.statement_readers.passwords.composite_password_provider import (
    CompositePasswordProvider,
)
from book_keeper.statement_readers.passwords.environment_password_provider import (
    EnvironmentPasswordProvider,
)
from book_keeper.statement_readers.passwords.local_config_password_provider import (
    LocalConfigPasswordProvider,
)
from book_keeper.statement_readers.passwords.mapping_password_provider import (
    MappingPasswordProvider,
)
from book_keeper.statement_readers.passwords.password_provider import (
    PasswordProvider,
)
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)
from book_keeper.statement_readers.readers.bank_accounts import (
    BobBankStatementReader,
    HdfcBankStatementReader,
    IciciBankStatementReader,
    SbiBankStatementReader,
)
from book_keeper.statement_readers.readers.credit_cards import (
    FederalCreditCardReader,
    HdfcCreditCardReader,
    IciciCreditCardReader,
    SbiCreditCardReader,
)
from book_keeper.statement_readers.registry.reader_registry import (
    ReaderRegistry,
)
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)
from book_keeper.statement_readers.storage import (
    DocumentStoreFactory,
    LocalDocumentStore,
    S3DocumentStore,
)


def extract_transactions(
    locations: list[str],
    *,
    passwords: Mapping[str, str] | None = None,
    config_path: str | Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Extract using environment JSON, an explicit dictionary, or a local file."""

    value = build_default_service(
        config_path=config_path,
        passwords=passwords,
    ).extract_many(locations)
    return value


def build_default_service(
    config_path: str | Path | None = None,
    *,
    passwords: Mapping[str, str] | None = None,
) -> StatementExtractionService:
    """Build a service that does not require a deployed password-config file.

    An explicit dictionary or local path overrides environment configuration.
    Without either, STATEMENT_PASSWORDS supplies the JSON alias dictionary.
    """

    if config_path is not None and passwords is not None:
        raise DocumentReadError("Choose either passwords or config_path")
    selected_provider: PasswordProvider
    if passwords is not None:
        selected_provider = MappingPasswordProvider(passwords)
    elif config_path is not None:
        selected_provider = LocalConfigPasswordProvider(config_path)
    else:
        selected_provider = EnvironmentPasswordProvider()

    document_store_factory = DocumentStoreFactory(
        stores=[
            S3DocumentStore(),
            LocalDocumentStore(),
        ]
    )
    password_provider = CompositePasswordProvider(
        providers=[
            selected_provider,
        ]
    )
    reader_registry = ReaderRegistry(
        readers=[
            HdfcCreditCardReader(),
            IciciCreditCardReader(),
            FederalCreditCardReader(),
            SbiCreditCardReader(),
            BobBankStatementReader(),
            HdfcBankStatementReader(),
            IciciBankStatementReader(),
            SbiBankStatementReader(),
        ]
    )

    return StatementExtractionService(
        document_store_factory=document_store_factory,
        password_provider=password_provider,
        pdf_document_reader=PdfDocumentReader(),
        reader_registry=reader_registry,
    )
