"""Synthetic weekly tables. No private documents or environment access."""

from decimal import Decimal

import pytest

from book_keeper.database_writer.serialization import result_fingerprint
from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.readers.zerodha_funds import (
    ZerodhaFundsReader,
)
from tests.book_keeper.samples import funds_context, funds_row, page_for

reader = ZerodhaFundsReader()


def test_pending_evidence_is_ordered_and_never_posted():
    posted = funds_row()
    pending = funds_row(balance="NA")
    pending[1] = "2026-09-14"
    result = reader.read(funds_context([posted], [pending, pending]))
    assert len(result.transactions) == 1
    assert result.transactions[0].amount == Decimal("10.00")
    fields = result.transactions[0].metadata["reported_fields"]
    assert fields["settlement_date"] is None
    assert fields["settlement_no"] is None
    assert fields["voucher_no"] == "V1"
    assert fields["balance"] == "90.00"
    assert result.metadata["running_balances_validated"] == 0
    evidence = result.metadata["pending_rows"]
    assert len(evidence) == 2 and evidence[0] == evidence[1]
    assert evidence[0]["settlement_date"] == "2026-09-14"
    changed = reader.read(funds_context([posted], [pending]))
    assert result.document_key == changed.document_key
    assert result_fingerprint(result) != result_fingerprint(changed)


def test_explicit_quiet_week_without_reported_opening_or_totals():
    result = reader.read(funds_context())
    assert result.document_key
    assert result.transactions == []
    assert result.metadata["validated_empty"] is True
    assert result.metadata["pending_rows"] == []
    assert result.metadata["closing_balance"] == "100.00"
    assert "opening_balance" not in result.metadata
    assert "reported_credit_total" not in result.metadata
    assert result.metadata["running_balances_validated"] == 0
    for key in ("opening_check", "closing_check", "totals_check"):
        assert result.metadata[key] == "NOT_CHECKED"


def test_repeated_debits_with_negative_running_balance():
    rows = [funds_row(balance="0.00"), funds_row(balance="-10.00")]
    result = reader.read(funds_context(rows))
    assert len(result.transactions) == 2
    assert result.metadata["closing_balance"] == "-10.00"
    assert result.metadata["running_balances_validated"] == 1


@pytest.mark.parametrize(
    "row",
    [
        ["NA"] * 12,
        ["unexpected"],
        funds_row(debit="0.00"),
        funds_row(debit="1.2"),
        funds_row(debit="NaN"),
        funds_row(day="2026-02-30"),
        funds_row(credit="10.00"),
        funds_row(debit="-1.00"),
        funds_row(text=""),
        funds_row(balance="NaN"),
        funds_row(balance="81.00"),
        funds_row(day="2026-09-30"),
    ],
)
def test_reject_unknown_or_inconsistent_cash_row(row):
    with pytest.raises(StatementValidationError):
        reader.read(funds_context([funds_row(), row]))


@pytest.mark.parametrize(
    "row",
    [
        ["NA"] * 11,
        funds_row(),
        funds_row(balance="NA", credit="20.00"),
        funds_row(balance="NA", day="invalid"),
        ["NA"] * 12,
    ],
)
def test_reject_unknown_pending_row_even_after_valid_cash(row):
    with pytest.raises(StatementValidationError):
        reader.read(
            funds_context([funds_row()], [funds_row(balance="NA"), row])
        )


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.append(page_for()),
        lambda p: p[0].extract_tables.return_value.append([]),
        lambda p: p[0].extract_tables.return_value.pop(),
        lambda p: p[0].extract_tables.return_value[0].pop(),
        lambda p: p[0].extract_tables.return_value[1][0].reverse(),
        lambda p: p[0].extract_tables.return_value[0][1].__setitem__(1, ""),
        lambda p: p[0].extract_tables.return_value[0][1].__setitem__(2, None),
    ],
)
def test_unknown_structure(change):
    context = funds_context()
    change(context.pdf_document.pdf.pages)
    with pytest.raises(StatementValidationError):
        reader.read(context)


@pytest.mark.parametrize(
    "before,after",
    [
        ("Zerodha Broking", "Other Broking"),
        ("UCC: TEST01", ""),
        ("UCC: TEST01", "UCC:"),
        ("UCC: TEST01", "UCC: TEST01 UCC:"),
        ("UCC: TEST01", "UCC: TEST01 UCC: TEST02"),
        ("From Date: 2026-09-07", "From Date: 2026-09-08"),
        ("as on 2026-09-12", "as on 2026-09-13"),
        ("clear balance", "other balance"),
        ("Accounts of Funds", "Accounts of Securities"),
    ],
)
def test_identity_and_heading_checks(before, after):
    context = funds_context()
    page = context.pdf_document.pdf.pages[0]
    page.extract_text.return_value = page.extract_text().replace(before, after)
    if before in ("Zerodha Broking", "Accounts of Funds"):
        assert not reader.can_read(context)
    with pytest.raises(StatementValidationError):
        reader.read(context)


def _draw_week(context):
    """Exercise pdfplumber's actual cell boundaries without storing a PDF."""
    from io import BytesIO

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    drawing = []

    def write(x, y, text):
        drawing.append(f"BT /F1 8 Tf {x} {y} Td ({text}) Tj ET")

    page = context.pdf_document.pdf.pages[0]
    title = page.extract_text().splitlines()
    for i, line in enumerate(title[:-1]):
        write(20, 680 - 15 * i, line)
    write(20, 370, title[-1])
    for top, rows in zip((530, 330), page.extract_tables(), strict=True):
        bottom = top - 30 * len(rows)
        for i in range(len(rows) + 1):
            y = top - 30 * i
            drawing.append(f"20 {y} m 1820 {y} l S")
        for i in range(13):
            x = 20 + i * 150
            drawing.append(f"{x} {top} m {x} {bottom} l S")
        for i, row in enumerate(rows):
            for j, value in enumerate(row):
                for k, line in enumerate(value.splitlines()):
                    write(23 + j * 150, top - 30 * i - 11 - 10 * k, line)
    writer = PdfWriter()
    page = writer.add_blank_page(width=1840, height=720)
    stream = DecodedStreamObject()
    stream.set_data("\n".join(drawing).encode("ascii"))
    page.replace_contents(stream)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize("active", [True, False])
def test_default_service_from_pdf_bytes(tmp_path, active):
    from book_keeper.statement_readers.api import extract_transactions

    context = funds_context()
    if active:
        context = funds_context(
            [funds_row(), funds_row(balance="80.00")],
            [funds_row(balance="NA")],
        )
    path = tmp_path / "renamed.pdf"
    path.write_bytes(_draw_week(context))
    grouped = extract_transactions([str(path)])
    assert list(grouped) == [reader.reader_key]
    assert len(grouped[reader.reader_key]) == (2 if active else 0)


@pytest.mark.parametrize(
    ("changes", "accepted"),
    [
        ({"account": "AB1234"}, True),
        # Another broker can use the same form, so its client code is refused.
        ({"account": "A1234567"}, False),
        ({"account": "AB1234", "cash": [funds_row(text="Broker")]}, False),
    ],
)
def test_quiet_week_that_does_not_name_the_broker(tmp_path, changes, accepted):
    """Real weeks name the broker only inside the rows of movements."""
    from book_keeper.statement_readers.api import extract_transactions
    from book_keeper.statement_readers.exceptions import (
        UnsupportedStatementError,
    )

    path = tmp_path / "week.pdf"
    path.write_bytes(_draw_week(funds_context(heading="Client", **changes)))
    if accepted:
        assert extract_transactions([str(path)]) == {reader.reader_key: []}
    else:
        with pytest.raises(UnsupportedStatementError):
            extract_transactions([str(path)])
