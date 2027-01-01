"""Pin the identities that stored rows depend on.

A saved document is recognised by its fingerprint and document key. If code
starts to compute them differently, documents that are already stored look new
or changed. They are then saved twice or held as a conflict.

A failure here usually means that a refactor changed stored data. Fix the code.
Change a pinned value only with a migration plan for the rows that are stored.
"""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from book_keeper.database_writer.serialization import (
    order_batches,
    record_batches,
    result_fingerprint,
    source_batches,
    statement_fields,
    statement_fingerprint,
    transaction_hash,
)
from book_keeper.investments.coin import CoinReader
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)
from book_keeper.statement_readers.utils.document_identity import document_key
from tests.book_keeper import test_coin_ingestion as coin
from tests.book_keeper import test_reader_contract as contract
from tests.book_keeper import test_vested_ingestion as vested
from tests.book_keeper import vested_samples
from tests.book_keeper.investment_samples import (
    cas_pages,
    early_2024_note_pages,
    investment_context,
    late_2024_note_pages,
    note_pages,
    older_cas_pages,
)
from tests.book_keeper.ledger_samples import ACTIVE_WEEK, PENDING, ledger_pdf
from tests.book_keeper.passbook_samples import RUNNING, passbook
from tests.book_keeper.pension_samples import (
    annual,
    pension_pages,
    recent_pages,
)
from tests.book_keeper.salary_samples import LAYOUTS, salary_pages

PINNED = json.loads(
    Path(__file__).with_name("stored_identity.json").read_text("utf-8")
)
ROW = FinancialTransaction(
    source_uri="s3://test/one.pdf",
    source_type="bank_account",
    institution="Sample",
    institution_key="sample_bank_account",
    account_identifier="XXXX1234",
    transaction_date=date(2026, 9, 10),
    description="  Café\n SHOP  ",
    amount=Decimal("1250.50"),
    currency="INR",
    direction="debit",
    signed_amount=Decimal("1250.50"),
    reference_number="REF1",
)


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def test_the_transaction_hash_has_this_exact_form():
    assert transaction_hash(ROW) == digest(
        '["sample_bank_account","XXXX1234","2026-09-10","INR","debit",'
        '"1250.5","café shop","REF1"]'
    )
    bare = replace(ROW, account_identifier=None, reference_number=None)
    assert transaction_hash(bare) == digest(
        '["sample_bank_account",null,"2026-09-10","INR","debit",'
        '"1250.5","café shop",null]'
    )


@pytest.mark.parametrize(
    ("amount", "printed"),
    [("10.00", "10"), ("100", "100"), ("1E+2", "100"), ("0.10", "0.1")],
)
def test_equal_amounts_have_one_form_in_the_hash(amount, printed):
    row = replace(ROW, amount=Decimal(amount))
    assert transaction_hash(row) == digest(
        '["sample_bank_account","XXXX1234","2026-09-10","INR","debit",'
        f'"{printed}","café shop","REF1"]'
    )


def test_the_statement_fingerprint_has_this_exact_form():
    """Migration 0008 computes the same value in SQL."""
    full = replace(
        ROW,
        posted_date=date(2026, 9, 11),
        reward_points=3,
        metadata={
            "balance": "90.00",
            "value_date": "2026-09-12",
            "transaction_time": "10:30",
        },
    )
    row_hash = transaction_hash(ROW)
    assert statement_fingerprint([full, ROW, ROW]) == digest(
        f"{row_hash}|2026-09-11|3|90.00|2026-09-12|10:30\n"
        f"{row_hash}|||||\n"
        f"{row_hash}|||||\n"
    )


def test_numbers_are_stored_in_full():
    """Python prints very small and rounded numbers with an exponent."""
    row = replace(
        ROW, amount=Decimal("0.0000001"), metadata={"units": Decimal("1E+2")}
    )
    ((encoded,),) = source_batches([row])
    fields = json.loads(encoded)
    assert fields["amount"] == "0.0000001"
    assert fields["raw_fields"]["metadata"] == {"units": "100"}


def test_the_document_key_has_this_exact_form():
    assert document_key("reader", "Café", "2026-09") == digest(
        '["document-key-v1","reader","Café","2026-09"]'
    )


def from_context(context):
    registry = build_default_service()._reader_registry
    return registry.resolve(context).read(context)


def from_pages(pages):
    return from_context(investment_context(pages))


def older_ledger():
    source = StatementInput(
        "ledger.pdf", ledger_pdf(ACTIVE_WEEK, [PENDING], split=2)
    )
    with PdfDocumentReader().open(source) as document:
        return from_context(StatementContext(source, document))


def from_email(revision, data):
    store = Mock()
    store.read.return_value = SimpleNamespace(
        content=json.dumps(data).encode()
    )
    return CoinReader("test", coin.PREFIX, store).read(revision)


def redemption(amount="₹99.75"):
    row = (
        "<tr><td>Synthetic<br><span>NAV: ₹10.5000</span></td>"
        f"<td>{amount}<br><span>9.5 units</span></td></tr>"
    )
    exported = coin.export("redemption", row + coin.CREDIT_NOTE)
    return from_email(coin.REV, coin.envelope_of(exported))


def vested_email(content):
    return from_email(vested.REVISION, vested.envelope(content))


SAMPLES = {
    **{
        key: lambda build=build: from_context(build(contract.VALID))
        for key, build in contract.BUILDERS.items()
    },
    "icici_credit_card, custom font": lambda: from_context(
        contract.icici_glyphs(["10.00", "20.00"])
    ),
    "hdfc_bank_account, merged row": lambda: from_context(
        contract.merged_hdfc_rows()
    ),
    "zerodha_broker_ledger, older": older_ledger,
    "zerodha_contract_note": lambda: from_pages(note_pages()),
    "zerodha_contract_note, early 2024": lambda: from_pages(
        early_2024_note_pages()
    ),
    "zerodha_contract_note, late 2024": lambda: from_pages(
        late_2024_note_pages()
    ),
    "cdsl_cas": lambda: from_pages(cas_pages()),
    "cdsl_cas, wide": lambda: from_pages(cas_pages(wide=True)),
    "cdsl_cas, commission": lambda: from_pages(cas_pages(commission=True)),
    "cdsl_cas, older": lambda: from_pages(older_cas_pages()),
    "nps_statement": lambda: from_pages(pension_pages()),
    "nps_statement, annual": lambda: from_pages(annual(pension_pages())),
    "nps_statement, 2026": lambda: from_pages(recent_pages()),
    **{
        f"salary_slip, {layout}": lambda layout=layout: from_pages(
            salary_pages(layout)
        )
        for layout in LAYOUTS
    },
    "epf_passbook": lambda: from_pages([passbook(RUNNING)]),
    "coin_report_v1, allotment": lambda: from_email(
        coin.REV, coin.envelope(2)
    ),
    "coin_report_v1, redemption": redemption,
    # Some reports print large amounts like this. They are stored in full.
    "coin_report_v1, shortened amount": lambda: redemption("₹1.5e+06"),
    "vested_email_v1, order": lambda: vested_email(vested_samples.order()),
    "vested_email_v1, dividend": lambda: vested_email(
        vested_samples.dividend()
    ),
    "vested_email_v1, deposit": lambda: vested_email(vested_samples.deposit()),
    "vested_email_v1, recurring": lambda: vested_email(
        vested_samples.recurring()
    ),
}


def stored(result):
    """Return every value that is written for one document.

    PostgreSQL ignores the order of JSON keys, so sort them here as well.
    """
    fields = statement_fields(result)
    fields["metadata"] = json.loads(fields["metadata"])
    collections = {
        "transactions": source_batches(result.transactions),
        "orders": order_batches(result),
        **{
            name: record_batches(getattr(result, name))
            for name in (
                "trades",
                "charges",
                "assets",
                "pensions",
                "salaries",
                "us_transactions",
            )
        },
    }
    # Added later. Without it, the older documents keep their pinned values.
    if result.passbook_entries:
        collections["passbook_entries"] = record_batches(
            result.passbook_entries
        )
    rows = {
        name: [json.loads(row) for batch in batches for row in batch]
        for name, batches in collections.items()
    }
    return json.dumps([fields, rows], ensure_ascii=False, sort_keys=True)


def test_every_reader_and_sample_is_pinned():
    assert set(PINNED) == set(SAMPLES)
    readers = build_default_service()._reader_registry._readers
    keys = {name.partition(",")[0] for name in SAMPLES}
    assert keys == {
        *(reader.reader_key for reader in readers),
        "coin_report_v1",
        "vested_email_v1",
    }


@pytest.mark.parametrize("name", SAMPLES)
def test_a_stored_document_keeps_its_identity(name):
    result = SAMPLES[name]()
    assert result.reader_key == name.partition(",")[0]
    actual = {
        "fingerprint": result_fingerprint(result),
        "document_key": result.document_key,
        "stored_values": digest(stored(result)),
    }
    assert actual == PINNED.get(name)
