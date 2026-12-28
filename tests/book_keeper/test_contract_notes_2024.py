"""Read the two contract note layouts of 2024, and refuse edits."""

from copy import deepcopy
from datetime import date
from decimal import Decimal as D

import pytest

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
from tests.book_keeper.investment_samples import (
    change,
    early_2024_note_pages,
    investment_context,
    late_2024_note_pages,
    render_pdf,
)

_REFUSED = (ExtractionError, StatementValidationError)
_LAYOUTS = [early_2024_note_pages, late_2024_note_pages]


def read(pages):
    context = investment_context(pages)
    registry = build_default_service()._reader_registry
    return registry.resolve(context).read(context)


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_both_layouts_keep_equity_and_derivatives(layout):
    result = read(layout())
    assert result.reader_key == "zerodha_contract_note"
    assert [
        (t.isin, t.contract, t.exchange, t.side, t.quantity, t.net_value)
        for t in result.trades
    ] == [
        ("INE000A01010", None, "NSE", "B", D(2), D("-200.00")),
        ("INE000A01010", None, "BSE", "B", D(1), D("-100.10")),
        ("INE000A01010", None, "NSE", "S", D(1), D("101.00")),
        (None, "SMP24AUG1CE", "NSE", "B", D(50), D("-102.50")),
        (None, "SMP24AUG1CE", "NSE", "S", D(25), D("75.00")),
        (None, "SMP24AUG1CE", "NSE", "S", D(25), D("77.50")),
    ]
    # Only a security settles, and brokerage is not printed for a fill.
    assert [t.settlement_date is None for t in result.trades] == (
        [False] * 3 + [True] * 3
    )
    assert {t.brokerage for t in result.trades} == {None}
    assert [c.amount for c in result.charges if c.segment == "Equity"] == [
        D(v) for v in ("-0.10", "-0.01", "-0.02", "-0.40", "-0.05")
    ]
    assert [c.amount for c in result.charges if c.segment != "Equity"] == [
        D(v) for v in ("-40.00", "-0.13", "-7.22", "-0.10", "0.00")
    ]
    assert result.metadata["reported_check"] == "MATCHED"
    assert result.metadata["segment_differences"] == ["0.00", "0.00"]


def test_each_layout_keeps_its_dates_and_note_number():
    early, late = (read(layout()) for layout in _LAYOUTS)
    assert early.metadata["note_number"] == "TEST/1"
    assert early.trades[0].settlement_date == date(2024, 7, 2)
    assert late.metadata["note_number"] == "TEST/2"
    assert late.trades[0].settlement_date == date(2024, 8, 2)
    assert early.document_key != late.document_key


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_a_rendered_pdf_gives_the_same_result(layout):
    source = StatementInput("renamed.pdf", render_pdf(layout()))
    with PdfDocumentReader().open(source) as document:
        context = StatementContext(source, document)
        registry = build_default_service()._reader_registry
        result = registry.resolve(context).read(context)
    expected = read(layout())
    assert result.trades == expected.trades
    assert result.charges == expected.charges
    assert result.document_key == expected.document_key


def only_options(pages):
    """Remove the equity segment, as most notes of 2024 print it."""
    pages = deepcopy(pages)
    for page in pages:
        for item in page:
            if isinstance(item, list) and item[0][1:2] == ["Equity"]:
                if len(item) == 12:
                    for row in item[1:]:
                        row[1], row[3] = "", row[2]
                    item[1][1] = item[-1][1] = "0.00"
            if isinstance(item, list) and "Settlement" in str(item):
                for row in item:
                    row[-2 if len(row) == 5 else 1] = (
                        row[-2 if len(row) == 5 else 1]
                        if "CM" in str(row)
                        else ""
                    )
    return pages


def test_a_note_with_options_only_has_no_settlement():
    pages = only_options(early_2024_note_pages())
    del pages[1]
    result = read(pages)
    assert {t.isin for t in result.trades} == {None}
    assert {c.segment for c in result.charges} == {"Futures and Options"}
    assert result.metadata["settlement_number"] is None
    pages = only_options(late_2024_note_pages())
    del pages[1][1:3], pages[4][:2]
    assert len(read(pages).trades) == 3


def test_a_sale_printed_with_a_minus_sign_is_counted():
    result = read(change(late_2024_note_pages(), "152.50", "\u2212152.50"))
    assert result.metadata["reversed_summary_signs"] == 1
    assert result.trades == read(late_2024_note_pages()).trades
    # A purchase must be negative.
    with pytest.raises(StatementValidationError):
        read(change(late_2024_note_pages(), "\u2212102.50", "102.50"))


@pytest.mark.parametrize(
    ("net", "total", "check"),
    [
        ("2.55", "(197.13)", "MATCHED"),
        ("2.56", "(197.12)", "ROUNDING_DIFFERENCE"),
        ("2.54", "(197.13)", "ROUNDING_DIFFERENCE"),
        ("2.57", "(197.11)", None),
        ("2.55", "(197.11)", None),
    ],
)
@pytest.mark.parametrize("layout", _LAYOUTS)
def test_net_amounts_may_differ_by_one_paisa(layout, net, total, check):
    pages = change(change(layout(), "2.55", net), "(197.13)", total)
    if check is None:
        with pytest.raises(StatementValidationError):
            read(pages)
    else:
        assert read(pages).metadata["reported_check"] == check


@pytest.mark.parametrize(
    ("old", "new", "nth"),
    [
        ("100.00", "100.01", 0),
        ("100.00", "100.01", 1),
        ("(200.00)", "200.00", 0),
        ("SAMPLE-EQ/\nINE000A01010", "SAMPLE-EQ/\nINE000A01028", 0),
        ("SAMPLE-EQ/\nINE000A01010", "SAMPLE-EQ", 0),
        ("SMP24AUG1CE", "SMP24AUG2CE", 0),
        ("SMP24AUG1CE", "Unknown contract", 0),
        ("50", "51", 0),
        ("B", "S", 0),
        ("NSE", "MCX", 0),
        ("10:00:01", "10:61:01", 0),
        ("50.00", "51.00", 0),
        ("(40.00)", "40.00", 0),
        ("(40.00)", "(41.00)", 0),
        ("(40.10)", "(40.30)", 0),
        ("CGST (@9%)3", "New levy", 0),
        ("Equity", "Currency", 0),
        ("TEST01", "TEST02", 0),
        ("BSE-CM", "MCX-CM", 0),
    ],
)
@pytest.mark.parametrize("layout", _LAYOUTS)
def test_an_altered_value_is_refused(layout, old, new, nth):
    with pytest.raises(_REFUSED):
        read(change(layout(), old, new, nth=nth))


@pytest.mark.parametrize(
    ("layout", "old", "new"),
    [
        (early_2024_note_pages, "Sub Total", "Subtotal"),
        (early_2024_note_pages, "Net Total", "Total"),
        (early_2024_note_pages, "2024-07-02", "2024-06-30"),
        (early_2024_note_pages, "2024-07-02", ""),
        (late_2024_note_pages, "02/08/2024", "31/07/2024"),
        (late_2024_note_pages, "2024002", ""),
        (late_2024_note_pages, "100.03", "100.05"),
        (late_2024_note_pages, "3.05", "3.06"),
        (late_2024_note_pages, "152.50", "152.51"),
        (late_2024_note_pages, "SMP24AUG1CE\n- NSE", "OTHER\n- NSE"),
        (late_2024_note_pages, "SMP24AUG1CE\n- NSE", "A24AUG1CE - BSE"),
    ],
)
def test_an_altered_check_is_refused(layout, old, new):
    with pytest.raises(_REFUSED):
        read(change(layout(), old, new))


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_a_missing_or_repeated_row_or_table_is_refused(layout):
    """Remove and repeat every row of every table that carries a check."""
    original = layout()
    accepted = []
    for number, page in enumerate(original):
        for index, item in enumerate(page):
            if not isinstance(item, list) or "Synthetic" in str(item):
                continue
            for row in [None, *range(len(item))]:
                for repeat in (False, True):
                    pages = deepcopy(original)
                    target = pages[number] if row is None else item
                    if row is not None:
                        target = pages[number][index]
                    place = index if row is None else row
                    if repeat:
                        target.insert(place, deepcopy(target[place]))
                    else:
                        del target[place]
                    if [] in pages[number]:
                        pages[number].remove([])
                    try:
                        read(pages)
                    except _REFUSED:
                        continue
                    accepted.append((number, index, row, repeat))
    assert accepted == []
