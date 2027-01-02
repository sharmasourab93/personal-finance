"""Read synthetic contract notes and account statements, and refuse edits."""

from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest

from book_keeper.database_writer.aurora_writer import (
    AuroraWriter,
    StatementRevisionConflict,
)
from book_keeper.database_writer.serialization import result_fingerprint
from book_keeper.ingestion_models import StatementRevision
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import (
    ExtractionError,
    StatementValidationError,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)
from tests.book_keeper.fake_database import FakeDatabase
from tests.book_keeper.investment_samples import (
    ACTIVE,
    BONDS,
    EMPTY,
    FIRST,
    UNUSED,
    cas_pages,
    change,
    investment_context,
    note_pages,
    older_cas_pages,
    render_pdf,
)

_REFUSED = (ExtractionError, StatementValidationError)
_NET = "(503.14)"
_QUIET = "No Transaction during the period"
_PLEDGES = "No Margin Re-Pledge Transaction during the period"


# The statement prints no second figure for these, so losing one is not
# noticed: the earliest movements of an account, a pledge, which changes no
# balance, and a tax row, which is kept only as printed cells.
_OLDER_GAPS = [(3, 12, None), (3, 12, 1), (3, 12, 3), (7, 3, 1)]


def read(pages):
    context = investment_context(pages)
    registry = build_default_service()._reader_registry
    return registry.resolve(context).read(context)


def with_net(value):
    """Change the net amount in the segment and in the total column."""
    return change(change(note_pages(), _NET, value), _NET, value)


def test_contract_note_keeps_every_fill_and_charge():
    result = read(note_pages())
    assert result.reader_key == "zerodha_contract_note"
    assert [(t.side, t.quantity, t.net_value) for t in result.trades] == [
        ("B", D(2), D("-200.00")),
        ("B", D(2), D("-200.00")),
        ("B", D(3), D("-303.00")),
        ("S", D(4), D("201.00")),
    ]
    assert result.trades[0] == result.trades[1]
    assert {t.trade_date for t in result.trades} == {date(2026, 9, 10)}
    assert {t.settlement_date for t in result.trades} == {date(2026, 9, 11)}
    # IGST is not printed, so it is not stored as a zero charge.
    assert len(result.charges) == 8
    assert sum(c.amount for c in result.charges) == D("-1.14")
    assert result.metadata["reported_check"] == "MATCHED"
    assert result.transactions == []


@pytest.mark.parametrize(
    ("net", "difference"),
    [
        ("(503.1399)", "0.0001"),
        ("(503.1401)", "-0.0001"),
        ("(503.13)", "0.01"),
        ("(503.15)", "-0.01"),
    ],
)
def test_contract_note_records_a_printed_rounding_difference(net, difference):
    metadata = read(with_net(net)).metadata
    assert metadata["reported_check"] == "ROUNDING_DIFFERENCE"
    assert metadata["net_difference"] == difference


@pytest.mark.parametrize(
    "net",
    [
        "(503.12)",
        "(503.16)",
        "(503.1398)",
        "(503.135)",
        "(503.1301)",
        "503.14",
    ],
)
def test_contract_note_refuses_a_larger_difference(net):
    with pytest.raises(StatementValidationError, match="note_net"):
        read(with_net(net))


@pytest.mark.parametrize(
    ("old", "new", "nth"),
    [
        ("100.0000", "100.0100", 0),
        ("(200.00)", "(200.01)", 0),
        ("(200.00)", "200.00", 0),
        ("2", "2.5", 0),
        ("B", "S", 0),
        ("B", "X", 0),
        ("NSE", "MCX", 0),
        ("10:00:01", "25:00:01", 0),
        ("SYNTHETIC/\nINE000A01028", "SYNTHETIC", 0),
        ("SYNTHETIC/\nINE000A01028", "SYNTHETIC/\nINE000A01036", 0),
        ("100.4286", "100.4285", 0),
        ("100.4286", "100.4285", 1),
        ("703.00", "704.00", 0),
        ("(0.01)", "0.01", 0),
        ("(0.02)", "(0.12)", 0),
        ("-502.00", "-501.00", 0),
        ("CGST", "New levy", 0),
        ("Order no.", "Reference", 0),
        ("WAP (Weighted\nAverage Price)", "Price", 0),
        ("Trade date:", "Date:", 0),
        ("10/09/2026", "12/09/2026", 0),
        ("Annexure A\nEquity", "Annexure A\nCurrency", 0),
        ("2026001", "", 0),
    ],
)
def test_contract_note_refuses_an_altered_value(old, new, nth):
    with pytest.raises(_REFUSED):
        read(change(note_pages(), old, new, nth=nth))


@pytest.mark.parametrize("row", [1, 3, 4])
def test_contract_note_refuses_a_missing_or_repeated_fill(row):
    for edit in ("missing", "repeated"):
        pages = note_pages()
        fills = pages[4][1]
        if edit == "missing":
            del fills[row]
        else:
            fills.insert(row, list(fills[row]))
        with pytest.raises(StatementValidationError):
            read(pages)


@pytest.mark.parametrize("page", [1, 2, 3])
def test_contract_note_refuses_a_missing_page(page):
    pages = note_pages()
    del pages[page]
    with pytest.raises(StatementValidationError):
        read(pages)


def assets(result, kind):
    return [row for row in result.assets if row.kind == kind]


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("commission", [False, True])
def test_cas_keeps_holdings_and_movements_by_account(wide, commission):
    result = read(cas_pages(wide=wide, commission=commission))
    assert (result.reader_key, result.source_type) == ("cdsl_cas", "cas")
    assert [
        (row.account, row.isin, row.units, row.valuation)
        for row in assets(result, "holding")
    ] == [
        (FIRST, "INF000A01011", D("1.000"), D("10.00")),
        (FIRST, "INF000A01029", D("2.000"), D("40.00")),
        # A dash is kept as "not printed" and never becomes a zero.
        (ACTIVE, "INE000B01012", None, D("0.00")),
        (ACTIVE, "INF000B01028", D("13.500"), D("405.00")),
        (BONDS, "INE000C07014", D(2), D("2000.00")),
    ]
    assert [
        (row.account, row.as_of.day, row.credit, row.debit, row.closing)
        for row in assets(result, "movement")
    ] == [
        (ACTIVE, 4, None, D(5), D(0)),
        (ACTIVE, 5, D("2.500"), None, D("12.500")),
        (ACTIVE, 12, D("1.000"), None, D("13.500")),
        (BONDS, 10, None, D(1), D(2)),
    ]
    (fund,) = assets(result, "fund_holding")
    assert (fund.account, fund.isin, fund.units, fund.price) == (
        "12345/1",
        "INF000D01012",
        D(4),
        D(25),
    )
    assert [a["account"] for a in result.metadata["accounts"]] == [
        FIRST,
        EMPTY,
        ACTIVE,
        BONDS,
        UNUSED,
    ]
    assert len(result.metadata["commission_rows"]) == commission
    assert result.trades == result.charges == ()
    assert result.transactions == []


def test_cas_reads_the_features_of_older_months():
    result = read(older_cas_pages())
    assert [
        (row.isin, row.credit, row.closing, row.opening == row.closing)
        for row in assets(result, "movement") + assets(result, "pledge")
        if row.isin == "INF000B01028"
    ] == [
        ("INF000B01028", D("2.500"), D("12.500"), False),
        ("INF000B01028", D("0.500"), D("13.000"), False),
        ("INF000B01028", D("0.500"), D("13.500"), False),
        ("INF000B01028", D("3.000"), D("12.500"), True),
    ]
    held = {row.isin: row for row in assets(result, "holding")}
    assert held["INE000B07020"].valuation == D("2000.00")
    # The mark is removed from the ISIN and stays in the printed cells.
    assert held["INF000B01028"].raw_cells[0].endswith("!!")
    assert held["INE000C07014"].price == 0
    assert [
        (row.account, row.isin, row.credit, row.debit, row.valuation)
        for row in assets(result, "fund_movement")
    ] == [
        ("12345/1", "INF000D01012", D(1), None, D(25)),
        ("12345/1", "INF000D01012", None, D("0.5"), D("12.5")),
    ]
    (fund,) = assets(result, "fund_holding")
    assert fund.isin == "INF000D01012"
    metadata = result.metadata
    assert metadata["continued_rows"] == 2
    assert metadata["unpriced_holdings"] == 1
    assert len(metadata["other_detail_rows"]) == 1


@pytest.mark.parametrize(
    ("old", "new", "nth"),
    [
        # Continued rows and pledges
        ("0.500", "0.600", 0),
        ("MP Acpt:1 CTRBO\n2 CR PB SG AL\nEX 3", "PAYOUT-CR", 0),
        ("BSECH-CR 1", "MP Acpt:1 CTRBO 2 CR PB SG AL EX 3", 0),
        ("Nominee Name : SYNTHETIC", _QUIET, 0),
        # Marks, locked units and bonds
        ("INF000B01028\n!!", "INF000B01028\n%", 0),
        ("Lockin", "Locked", 0),
        ("01-04-2027", "later", 0),
        ("1.500", "x", 0),
        ("1,000.00", "1,100.00", 1),
        ("Quantity", "Units", 0),
        ("0.0000", "1.0000", 0),
        (
            "Portfolio Value for Bonds ` 2,000.00 as on 30-09-2026",
            "Portfolio Value for Bonds ` 2,001.00 as on 30-09-2026",
            0,
        ),
        # Fund transactions
        ("3.500", "3.600", 0),
        ("4.000", "4.100", 0),
        ("4.000", "4.100", 1),
        ("02-09-2026", "02-10-2026", 0),
        ("-12.50", "12.50", 0),
        ("STT", "New tax", 0),
        ("Opening Balance", "Balance", 0),
        ("ISIN : INF000D01012 UCC : TEST", "UCC : TEST", 0),
        ("ISIN : INF000D01012 UCC : TEST", "ISIN : INF000D01038 UCC :", 0),
        ("NF000D01012", "NF000D01038", 0),
        (_QUIET, "02-09-2026 Purchase 25.00", 2),
    ],
)
def test_cas_refuses_an_altered_older_value(old, new, nth):
    with pytest.raises(_REFUSED):
        read(change(older_cas_pages(), old, new, nth=nth))


def test_cas_refuses_missing_rows_in_older_months():
    """Report any row or table that could be lost without an error."""
    original = older_cas_pages()
    expected = read(original).assets
    gaps = []
    for number in range(2, len(original) - 1):
        for index, item in enumerate(original[number]):
            if not isinstance(item, list):
                continue
            for row in [None, *range(len(item))]:
                pages = deepcopy(original)
                if row is None:
                    del pages[number][index]
                else:
                    del pages[number][index][row]
                    if not pages[number][index]:
                        continue
                try:
                    if read(pages).assets != expected:
                        gaps.append((number, index, row))
                except _REFUSED:
                    pass
    assert gaps == _OLDER_GAPS


def test_cas_restores_only_a_century_confirmed_by_the_period():
    result = read(cas_pages())
    bond = assets(result, "movement")[-1]
    assert bond.as_of == date(2026, 9, 10)
    assert "10-09-0026" in bond.raw_cells
    assert result.metadata["restored_dates"] == 1
    with pytest.raises(StatementValidationError, match="cas_period"):
        read(change(cas_pages(), "10-09-0026", "10-09-0025"))


@pytest.mark.parametrize(
    ("old", "new", "nth"),
    [
        # Movements
        ("04-09-2026", "04-10-2026", 0),
        ("5.000", "6.000", 0),
        ("2.500", "--", 0),
        ("2.500", "2.5OO", 0),
        ("12.500", "12.600", 0),
        ("12.500", "11.500", 1),
        ("EP-DR\nTxn:1", "", 0),
        ("Transaction\nParticulars", "Reason", 0),
        # Holdings
        ("INF000A01029", "INF000A01011", 0),
        ("INF000A01029", "SHORT", 0),
        ("1.000", "2.000", 0),
        ("40.00", "41.00", 0),
        ("40.00", "40.01", 0),
        ("2\n--", "2", 0),
        ("2\n--", "3\n--", 0),
        ("Current\nBal", "Total\nBal", 0),
        ("b) Pledge\nTransit", "", 0),
        ("Portfolio Value ` 50.00 as on 30-09-2026", "Subtotal", 0),
        (
            "Portfolio Value ` 50.00 as on 30-09-2026",
            "Portfolio Value ` 50.00 as on 29-09-2026",
            0,
        ),
        # Funds
        ("4.000", "5.000", 0),
        ("12345/1", "", 0),
        ("90.00", "x", 0),
        ("100.00", "101.00", 1),
        ("NAV (`)", "Price", 0),
        # Summary
        ("405.00", "406.00", 0),
        ("2", "3", 0),
        ("1 Folios", "2 Folios", 0),
        ("2,555.00", "2,556.00", 0),
        ("2,555.00", "2,556.00", 1),
        ("NSDL Demat Account", "Pension Account", 0),
        # Headings and sections
        ("HOLDING STATEMENT AS ON 30-09-2026", "HOLDINGS", 0),
        (
            "HOLDING STATEMENT AS ON 30-09-2026",
            "HOLDING STATEMENT AS ON 31-08-2026",
            0,
        ),
        (
            f"DP Name : EMPTY LIMITED BO ID : {EMPTY}",
            f"DP Name : EMPTY LIMITED BO ID : {ACTIVE}",
            0,
        ),
        (
            f"DP Name : EMPTY LIMITED BO ID : {EMPTY}",
            "DP Name : EMPTY LIMITED BO ID : 1234567800000009",
            0,
        ),
        (_QUIET, "Something new", 0),
        ("Nil Holding", "Something new", 0),
        (_PLEDGES, "Margin Pledge Transactions", 0),
        ("DEMAT ACCOUNTS HELD WITH NSDL", "OTHER ACCOUNTS", 0),
        ("MUTUAL FUND UNITS HELD WITH MF/RTA", "OTHER FUNDS", 0),
        ("NOTES TO CAS", "Notes", 0),
        ("Page 3 of 7", "Page 4 of 7", 0),
        ("CAS ID: TEST0001", "", 0),
        (
            "Statement for the period from 01-Sep-2026 to 30-Sep-2026",
            "Statement for the period from 01-Aug-2026 to 31-Aug-2026",
            0,
        ),
    ],
)
def test_cas_refuses_an_altered_value(old, new, nth):
    with pytest.raises(_REFUSED):
        read(change(cas_pages(), old, new, nth=nth))


def test_cas_refuses_every_missing_line_table_row_and_page():
    """Nothing printed inside an account section can disappear unnoticed."""
    original = cas_pages()
    accepted, gaps = [], []
    for number in range(2, len(original) - 1):
        for index, item in enumerate(original[number]):
            pages = deepcopy(original)
            del pages[number][index]
            attempts = [(number, index, None, pages)]
            if isinstance(item, list) and len(item) > 1:
                for row in range(len(item)):
                    pages = deepcopy(original)
                    del pages[number][index][row]
                    attempts.append((number, index, row, pages))
            for *place, pages in attempts:
                try:
                    if read(pages).assets == read(original).assets:
                        accepted.append(item)
                    else:
                        gaps.append(place)
                except _REFUSED:
                    pass
    # An account prints no other figure for its earliest movements. If their
    # text is on the page but outside a table, it is refused as unknown text.
    moves = len(original[3]) - 2
    assert gaps == [[3, moves, None], [3, moves, 1], [3, moves, 2]]
    # Only these can go, and the stored rows stay the same.
    for item in accepted:
        if isinstance(item, str):
            assert item.startswith(
                (
                    "Synthetic banner",
                    "TEST HOLDER",
                    "No Margin Re-Pledge",
                    "For any queries",
                )
            )
        else:
            assert item[0][0].startswith(("Summary of", "Synthetic load"))
    for number in range(1, len(original)):
        pages = deepcopy(original)
        del pages[number]
        with pytest.raises(_REFUSED):
            read(pages)


def test_cas_refuses_an_unknown_table_or_section():
    for extra in (
        [["New", "table"], ["1", "2"]],
        "NEW SECTION",
        [["New disclosure"]],
    ):
        pages = cas_pages()
        pages[4].insert(5, extra)
        with pytest.raises(StatementValidationError, match="cas_unknown"):
            read(pages)


def _spread(row, *places):
    """Add the empty columns that a joined table prints."""
    row = list(row)
    for place in places:
        row.insert(place, None)
    return row


def test_cas_reads_a_statement_without_mutual_funds():
    pages = cas_pages()
    summary = pages[1][2]
    del summary[8]
    summary[-2][3] = summary[-1][3] = "2,455.00"
    # Units that the summary does not count are refused.
    with pytest.raises(StatementValidationError, match="cas_funds"):
        read(pages)

    del pages[6]
    for index, page in enumerate(pages[1:], start=1):
        page[-1] = f"Page {index} of {len(pages) - 1}"
    result = read(pages)
    assert assets(result, "fund_holding") == []
    assert assets(result, "holding") == assets(read(cas_pages()), "holding")


def _heading_inside_the_holdings(pages):
    held = pages[4][5]
    held.append([pages[4].pop(6)] + [None] * 8)


def _legend_below_the_bonds(pages):
    bonds = pages[4][-2]
    bonds.append(["* ISIN Frozen for Debit"] + [None] * 7)


def _dash_printed_in_the_price(pages):
    row = pages[4][5][1]
    assert row[6:8] == ["--", "100.0000"]
    row[6:8] = ["-", "- 100.0000"]


@pytest.mark.parametrize(
    "alter",
    [
        _heading_inside_the_holdings,
        _legend_below_the_bonds,
        _dash_printed_in_the_price,
    ],
)
def test_cas_reads_another_layout_of_the_same_rows(alter):
    pages = older_cas_pages()
    expected = read(pages)
    alter(pages)
    result = read(pages)
    assert result.assets == expected.assets
    assert result.metadata == expected.metadata


def test_cas_refuses_an_unknown_line_below_the_bonds():
    pages = older_cas_pages()
    pages[4][-2].append(["New disclosure"] + [None] * 7)
    with pytest.raises(StatementValidationError, match="cas_bond"):
        read(pages)


def test_cas_reads_a_commission_table_joined_to_the_bonds():
    pages = older_cas_pages()
    expected = read(pages)
    commission = cas_pages(commission=True)[5][3]
    bonds = pages[4][-2]
    # Each table adds empty columns to the rows of the other one.
    bonds[:] = [_spread(row, 8) for row in bonds]
    bonds += [_spread(row, 2, 5) for row in commission]
    result = read(pages)
    assert result.assets == expected.assets
    assert result.metadata["commission_rows"] == [tuple(commission[-1])]


def test_cas_reads_a_commission_table_split_by_a_page():
    pages = cas_pages(commission=True)
    expected = read(pages)
    title, *rows = pages[5][3]
    pages[5].insert(4, deepcopy(rows))
    result = read(pages)
    assert result.assets == expected.assets
    assert result.metadata["commission_rows"] == [tuple(rows[-1])] * 2


def _sold_scheme(columns):
    """Print a scheme that was sold, below another one in the same table."""
    return [
        ["Folio No : 777/1 Mode of Holding : SINGLE"] + [None] * 8,
        ["ISIN : INF000D01038 UCC : TEST"] + [None] * 8,
        columns,
        ["", "Opening Balance", *[""] * 3, "1.000", *[""] * 3],
        ["04-09-2026", "Redemption", "-25.00", "25.0000", "25.0000"]
        + ["-1.000", "", "", ""],
        ["", "Closing Balance", *[""] * 3, "0.000", *[""] * 3],
    ]


def test_cas_reads_several_schemes_from_one_table():
    pages = older_cas_pages()
    expected = assets(read(pages), "fund_movement")
    columns = pages[6][6][2]
    assert columns[0] == "Date"
    pages[7][3] += _sold_scheme(columns)
    *first, sold = assets(read(pages), "fund_movement")
    assert first == expected
    assert (sold.account, sold.isin, sold.debit, sold.closing) == (
        "777/1",
        "INF000D01038",
        D(1),
        D(0),
    )

    pages[7][3][-1][5] = "1.000"
    with pytest.raises(StatementValidationError, match="cas_fund_movement"):
        read(pages)


def test_cas_identity_survives_a_correction():
    first = read(cas_pages())
    pages = change(cas_pages(), "PAYOUT-CR", "Corrected reason")
    second = read(pages)
    assert first.document_key == second.document_key
    assert result_fingerprint(first) != result_fingerprint(second)


@pytest.mark.parametrize(
    ("pages", "hindi"),
    [
        (cas_pages(), True),
        (cas_pages(wide=True, commission=True), True),
        (older_cas_pages(), True),
        (note_pages(), False),
    ],
    ids=["cas", "wide cas", "older cas", "contract note"],
)
def test_a_rendered_pdf_gives_the_same_result(pages, hindi):
    """Use the real PDF library, including an overlaid second font."""
    source = StatementInput("renamed.pdf", render_pdf(pages, hindi))
    with PdfDocumentReader().open(source) as document:
        context = StatementContext(source, document)
        registry = build_default_service()._reader_registry
        result = registry.resolve(context).read(context)
    expected = read(pages)
    assert result.document_key == expected.document_key
    assert result.trades == expected.trades
    assert result.charges == expected.charges
    assert result.assets == expected.assets


@pytest.mark.parametrize(
    ("pages", "old", "new", "expected"),
    [
        (
            note_pages(),
            "10:00:01",
            "10:00:02",
            {"trade_source_tracker": 4, "charge_source_tracker": 8},
        ),
        (
            cas_pages(),
            "PAYOUT-CR",
            "Corrected reason",
            {"asset_source_tracker": 10},
        ),
    ],
    ids=["contract note", "cas"],
)
def test_documents_are_saved_once_and_corrections_are_held(
    pages, old, new, expected
):
    database = FakeDatabase()
    writer = AuroraWriter(database.connect())

    def save(name, result):
        claim = writer.claim_statement(StatementRevision("b", name, "v1"))
        return writer.save_statement(claim, result)

    result = replace(read(pages), pdf_sha256="a" * 64)
    assert save("one/first.pdf", result)
    # A weekly or monthly file can reuse a name, and a copy can change it.
    assert not save("two/copy.pdf", replace(result, pdf_sha256="b" * 64))
    with pytest.raises(StatementRevisionConflict):
        save("three/fixed.pdf", read(change(pages, old, new)))
    tables = [row["table"].split(".")[-1] for row in database.investments]
    assert {name: tables.count(name) for name in set(tables)} == expected
