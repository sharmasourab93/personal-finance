"""Read the 17-column ledger, drawn with the faults that real files have."""

import json
from decimal import Decimal as D
from io import BytesIO

import pdfplumber
import pytest

from book_keeper.database_writer.serialization import (
    encode_source_row,
    result_fingerprint,
)
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)
from tests.book_keeper.ledger_samples import (
    ACCOUNT,
    ACTIVE_WEEK,
    HEADER,
    NOTHING,
    PENDING,
    PRIVATE,
    QUIET,
    ledger_pdf,
    ledger_row,
)

_AMOUNTS = [
    ("debit", D("50000.123456")),
    ("credit", D("10000.555555")),
    ("debit", D(70000)),
    ("credit", D("0.5")),
]


def read(content):
    source = StatementInput("ledger.pdf", content)
    with PdfDocumentReader().open(source) as document:
        context = StatementContext(source, document)
        registry = build_default_service()._reader_registry
        return registry.resolve(context).read(context)


def edited(index, column, value, rows=ACTIVE_WEEK):
    rows = [list(row) for row in rows]
    rows[index][column] = value
    return rows


def test_the_sample_has_the_faults_that_the_reader_repairs():
    """Show that ordinary extraction loses a digit and a row."""
    content = ledger_pdf(ACTIVE_WEEK, split=2)
    with pdfplumber.open(BytesIO(content)) as pdf:
        tables = [page.extract_tables() for page in pdf.pages]
    assert tables[0][0][1][14] != "50000.123456"
    assert len(tables[0][0]) == 3
    # Row three is in no table, and row four starts the next one.
    assert tables[1][0][0][15] == "0.5"


@pytest.mark.parametrize("split", [None, 1, 2, 3])
@pytest.mark.parametrize("cut_heading", [False, True])
def test_every_row_and_digit_survives_page_breaks(split, cut_heading):
    result = read(
        ledger_pdf(
            ACTIVE_WEEK, [PENDING], split=split, cut_heading=cut_heading
        )
    )
    rows = result.transactions
    assert [(r.direction, r.amount) for r in rows] == _AMOUNTS
    assert [r.metadata["balance"] for r in rows] == [
        "49999.88",
        "60000.44",
        "-9999.56",
        "-9999.06",
    ]
    fields = rows[2].metadata["reported_fields"]
    assert fields["settlement_date"] == "2024-07-03"
    assert fields["voucher_no"] == "DV-24/25-1001"
    assert rows[0].metadata["reported_fields"]["settlement_date"] is None
    assert result.reader_key == "zerodha_broker_ledger"
    assert result.account_identifier == ACCOUNT
    assert result.metadata["running_balances_validated"] == 3
    assert result.metadata["closing_balance"] == "-9999.06"
    (pending,) = result.metadata["pending_rows"]
    assert (pending["credit"], pending["balance"]) == ("25.5", "25.5")


@pytest.mark.parametrize("split", [None, 2])
def test_a_heading_may_start_the_next_page(split):
    result = read(
        ledger_pdf(ACTIVE_WEEK, [PENDING], split=split, move_heading=True)
    )
    assert [(r.direction, r.amount) for r in result.transactions] == _AMOUNTS
    assert len(result.metadata["pending_rows"]) == 1


def test_a_moved_heading_must_still_be_the_known_one():
    header = [*HEADER[:14], HEADER[15], HEADER[14], HEADER[16]]
    with pytest.raises(StatementValidationError):
        read(ledger_pdf(ACTIVE_WEEK, header=header, move_heading=True))


def test_pending_balances_add_up_from_zero():
    second = edited(0, 16, "51", [PENDING])[0]
    result = read(ledger_pdf(ACTIVE_WEEK, [PENDING, second]))
    balances = [row["balance"] for row in result.metadata["pending_rows"]]
    assert balances == ["25.5", "51"]


def test_the_layout_does_not_change_the_identity():
    first = read(ledger_pdf(ACTIVE_WEEK))
    second = read(ledger_pdf(ACTIVE_WEEK, split=2))
    assert first.document_key == second.document_key
    empty = read(ledger_pdf([QUIET]))
    assert empty.document_key == first.document_key
    assert result_fingerprint(empty) != result_fingerprint(first)


def test_a_quiet_week_keeps_its_balance():
    result = read(ledger_pdf([QUIET]))
    assert result.transactions == []
    assert result.metadata["validated_empty"] is True
    assert result.metadata["closing_balance"] == "100.5"
    assert result.metadata["pending_rows"] == []


def test_the_name_and_tax_number_are_never_stored():
    result = read(ledger_pdf(ACTIVE_WEEK, [PENDING]))
    stored = json.dumps(result.metadata) + "".join(
        encode_source_row(i, row) for i, row in enumerate(result.transactions)
    )
    assert not any(value in stored for value in PRIVATE)


def test_rounding_does_not_build_up():
    """Each balance is rounded from the one before, not from the start."""
    balance, rows = D(0), []
    for _ in range(12):
        balance += D("0.01")
        rows.append(ledger_row("0", "0.005001", str(balance)))
    assert len(read(ledger_pdf(rows)).transactions) == 12
    rows[5] = ledger_row("0", "0.004999", rows[5][-1])
    with pytest.raises(StatementValidationError):
        read(ledger_pdf(rows))


@pytest.mark.parametrize(
    ("index", "column", "value"),
    [
        (1, 0, "TEST02"),
        (1, 2, "TEST02"),
        (1, 1, ""),
        (1, 3, ""),
        (1, 5, "2024-07-09"),
        (1, 5, "NA"),
        (1, 6, "later"),
        (1, 7, ""),
        (1, 11, ""),
        (1, 12, ""),
        (1, 13, ""),
        (1, 14, "5"),
        (1, 14, ""),
        (1, 15, "10000.565555"),
        (1, 15, "10000.5555555"),
        (1, 15, "-10000.5"),
        (1, 16, "60000.45"),
        (1, 16, ""),
        (3, 16, "-9999.05"),
    ],
)
def test_an_altered_row_is_refused(index, column, value):
    with pytest.raises(StatementValidationError):
        read(ledger_pdf(edited(index, column, value)))


@pytest.mark.parametrize("row", [1, 2])
@pytest.mark.parametrize("split", [None, 2])
def test_a_missing_or_repeated_row_is_refused(row, split):
    for rows in (
        ACTIVE_WEEK[:row] + ACTIVE_WEEK[row + 1 :],
        ACTIVE_WEEK[:row] + ACTIVE_WEEK[row - 1 :],
    ):
        with pytest.raises(StatementValidationError):
            read(ledger_pdf(rows, split=split))


@pytest.mark.parametrize(
    "options",
    [
        {"title": ("Ledger Code:", "Accounts")},
        {"title": ("Ledger Code: TEST02", "Accounts")},
        {"title": ("Ledger Code: TEST01 Ledger Code: TEST01", "Accounts")},
        {"header": [*HEADER[:14], HEADER[15], HEADER[14], HEADER[16]]},
        {"pending": [NOTHING, NOTHING]},
        {"pending": [edited(0, 16, "NA", [PENDING])[0]]},
        {"pending": [edited(0, 16, "25.51", [PENDING])[0]]},
        {"pending": [PENDING, PENDING]},
        {"pending": [edited(0, 0, "TEST02", [PENDING])[0]]},
        {"pending": []},
        # A row that is printed outside every table.
        {"notes": f"{ACCOUNT} 2024-07-02 Synthetic"},
    ],
)
def test_an_unknown_structure_is_refused(options):
    options = {"cash": ACTIVE_WEEK, **options}
    with pytest.raises(StatementValidationError):
        read(ledger_pdf(**options))
