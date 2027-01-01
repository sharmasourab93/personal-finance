"""Extract transactions from PDFs already unlocked by the email reader."""

from __future__ import annotations

from typing import Any

from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)
from book_keeper.statement_readers.readers.bank_accounts import (
    BobBankStatementReader,
    HdfcBankStatementReader,
    IciciBankStatementReader,
    SbiBankStatementReader,
)
from book_keeper.statement_readers.readers.cdsl_cas import CdslCasReader
from book_keeper.statement_readers.readers.credit_cards import (
    FederalCreditCardReader,
    HdfcCreditCardReader,
    IciciCreditCardReader,
    SbiCreditCardReader,
)
from book_keeper.statement_readers.readers.epf_passbook import (
    EpfPassbookReader,
)
from book_keeper.statement_readers.readers.nps_statement import (
    NpsStatementReader,
)
from book_keeper.statement_readers.readers.salary_slip import SalarySlipReader
from book_keeper.statement_readers.readers.zerodha_contract import (
    ZerodhaContractReader,
)
from book_keeper.statement_readers.readers.zerodha_funds import (
    ZerodhaFundsReader,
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
) -> dict[str, list[dict[str, Any]]]:
    """Group transactions from unencrypted local or S3 PDFs by reader."""
    return build_default_service().extract_many(locations)


def build_default_service() -> StatementExtractionService:
    """Wire storage, PDF access and the supported statement readers."""
    document_store_factory = DocumentStoreFactory(
        stores=[
            S3DocumentStore(),
            LocalDocumentStore(),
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
            ZerodhaFundsReader(),
            ZerodhaContractReader(),
            CdslCasReader(),
            NpsStatementReader(),
            SalarySlipReader(),
            EpfPassbookReader(),
        ]
    )

    return StatementExtractionService(
        document_store_factory=document_store_factory,
        pdf_document_reader=PdfDocumentReader(),
        reader_registry=reader_registry,
    )
