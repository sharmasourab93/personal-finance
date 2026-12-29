"""Read invented salary slips, and refuse every inconsistent one."""

import json
from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal as D

import pytest

from book_keeper.database_writer import AuroraWriter
from book_keeper.database_writer.aurora_writer import StatementRevisionConflict
from book_keeper.database_writer.serialization import result_fingerprint
from book_keeper.ingestion_models import StatementRevision
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)
from book_keeper.statement_readers.readers.salary_slip import category
from tests.book_keeper.fake_database import FakeDatabase
from tests.book_keeper.investment_samples import (
    investment_context,
    render_pdf,
)
from tests.book_keeper.pension_samples import alter
from tests.book_keeper.salary_samples import CODE, LAYOUTS, PRIVATE
from tests.book_keeper.salary_samples import salary_pages as pages_of


def read(pages):
    context = investment_context(pages)
    registry = build_default_service()._reader_registry
    return registry.resolve(context).read(context)


@pytest.mark.parametrize("layout", LAYOUTS)
def test_every_layout_gives_the_same_lines(layout):
    result = read(pages_of(layout))
    assert (result.reader_key, result.source_type) == (
        "salary_slip",
        "salary_slip",
    )
    lines = [r for r in result.salaries if r.kind != "employer"]
    assert [
        (r.kind, r.category, r.description, r.amount, r.year_to_date)
        for r in lines
    ] == [
        ("earning", "basic", "Basic Salary", D(50000), D(100000)),
        ("earning", "house_rent", "House Rent Allowance", D(20000), D(40000)),
        ("earning", None, "Sample Award", D("1000.50"), D("1000.50")),
        ("deduction", "provident_fund", "Employee PF", D(6000), D(12000)),
        ("deduction", "income_tax", "Income Tax", D("5000.25"), D("10000.50")),
    ]
    assert {r.month for r in lines} == {date(2025, 5, 1)}
    # Keep the printed scale.
    assert str(lines[0].amount) == "50000.00"
    metadata = dict(result.metadata)
    assert len(metadata.pop("employer_group")) == 64
    assert metadata == {
        "statement_period": ["2025-05-01", "2025-05-31"],
        "total_earnings": "71000.50",
        "total_deductions": "11000.25",
        "net_pay": "60000.25",
        "total_earnings_ytd": "141000.50",
        "total_deductions_ytd": "22000.50",
        "year_to_date_check": "MATCHED",
        "unpaid_days": "1.50",
    }


def test_employer_contributions():
    def employer(layout):
        return [
            (r.category, r.description, r.amount, r.year_to_date)
            for r in read(pages_of(layout)).salaries
            if r.kind == "employer"
        ]

    assert employer("columns") == [
        ("provident_fund", "Employer Contribution to PF", None, D(9000))
    ]
    assert employer("lines") == [
        ("provident_fund", "Provident Fund Employer", D(6000), None),
        ("pension", "NPS Employer contribution", D(700), None),
    ]
    assert employer("cells") == employer("wide") == []


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_rendered_pdf_gives_the_same_result(layout):
    pages = pages_of(layout)
    source = StatementInput("renamed.pdf", render_pdf(pages))
    with PdfDocumentReader().open(source) as document:
        context = StatementContext(source, document)
        registry = build_default_service()._reader_registry
        result = registry.resolve(context).read(context)
    assert result_fingerprint(result) == result_fingerprint(read(pages))


@pytest.mark.parametrize("layout", LAYOUTS)
def test_personal_details_are_not_kept(layout):
    result = read(pages_of(layout))
    kept = json.dumps(
        [result.metadata, *map(asdict, result.salaries)], default=str
    )
    assert not [value for value in PRIVATE if value in kept]
    assert not [value for value in PRIVATE if value in repr(result)]


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ("50,000.00", "50,000.01", "total mismatch"),
        ("5,000.25", "5,000.26", "total mismatch"),
        ("71,000.50", "71,000.51", "total mismatch"),
        ("11,000.25", "11,000.24", "total mismatch"),
        ("60,000.25", "60,000.26", "total mismatch"),
        ("Net ", "Paid ", "salary_net"),
        ("May 2025", "Mai 2025", "investment_date"),
        (f"Employee Code : {CODE}", "Employee Code :", "investment_header"),
    ],
)
def test_a_changed_slip_is_refused(layout, old, new, code):
    with pytest.raises(StatementValidationError, match=code):
        read(alter(pages_of(layout), old, new))


@pytest.mark.parametrize(
    ("layout", "old", "new", "code"),
    [
        # A line without its amount, a lost label and a second total.
        ("lines", "Sample Award 1,000.50 1,000.50", "Note", "salary_line"),
        ("columns", "\nSample Award", "", "salary_columns"),
        ("cells", "Sample Award", "", "salary_columns"),
        ("cells", "Sample Award", "Total Award", "salary_line"),
        ("cells", "1,000.50", "", "salary_columns"),
        # Headings and totals that nobody has reviewed.
        ("cells", "Current Month", "Previous Month", "salary_table"),
        ("lines", "Earning Current Month YTD", "Earning YTD", "salary_table"),
        ("wide", "Total Deductions", "Deductions", "salary_total"),
        ("columns", "Total Earnings", "Sum", "salary_"),
        # The part that the employer pays.
        ("columns", "21,000.00", "21,000.01", "total mismatch"),
        ("columns", "Employer Contribution to PF", "Other", "salary_fund"),
        ("lines", "Employer 6,000.00", "Employer", "salary_fund"),
    ],
)
def test_an_unknown_line_is_refused(layout, old, new, code):
    with pytest.raises(StatementValidationError, match=code):
        read(alter(pages_of(layout), old, new))


def test_a_wrong_year_to_date_is_marked():
    result = read(alter(pages_of(), "100,000.00", "100,001.00"))
    assert result.metadata["year_to_date_check"] == "MISMATCH"
    assert result.salaries[0].year_to_date == D(100001)


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("BASIC", "basic"),
        ("HRA", "house_rent"),
        ("Food Allowance", "allowance"),
        ("Telephone Reimbursement", "reimbursement"),
        ("Annual Bonus", "bonus"),
        ("Provident Fund Deduction", "provident_fund"),
        ("Voluntary Provident Fund", "provident_fund"),
        ("NPS Contribution", "pension"),
        ("Income Tax Deduction", "income_tax"),
        ("PROF TAX", "professional_tax"),
        ("Labour Welfare Fund", "welfare_fund"),
        # Never guess from a part of the label.
        ("Income Tax Refund", None),
        ("Basic Training", None),
        ("Sample Award", None),
    ],
)
def test_categories(label, expected):
    assert category(label) == expected


def test_copies_are_saved_once_and_corrections_are_held():
    database = FakeDatabase()
    writer = AuroraWriter(database.connect())

    def save(name, pages, digest):
        claim = writer.claim_statement(StatementRevision("b", name, "v1"))
        result = replace(read(pages), pdf_sha256=digest * 64)
        return writer.save_statement(claim, result)

    pages = pages_of()
    assert save("salary/2025-05.pdf", pages, "a")
    assert len(database.investments) == 5
    assert {row["table"] for row in database.investments} == {
        "source.salary_source_tracker"
    }
    assert not save("salary/copy.pdf", pages, "b")
    with pytest.raises(StatementRevisionConflict):
        save("salary/new.pdf", alter(pages, "Sample Award", "Prize"), "c")
    # Another month and another employer are separate slips.
    assert save("salary/2025-06.pdf", pages_of(month="June 2025"), "d")
    assert save("salary/2025-05-2.pdf", pages_of(code="7654321"), "e")
    assert len(database.investments) == 15


def test_the_fingerprint_covers_every_line_and_rejects_mixed_results():
    result = read(pages_of())
    original = result_fingerprint(result)
    first = result.salaries[0]
    for changed in (
        replace(result, salaries=result.salaries[1:]),
        replace(
            result,
            salaries=(replace(first, raw_cells=("x",)), *result.salaries[1:]),
        ),
        replace(result, metadata={**result.metadata, "net_pay": "1"}),
    ):
        assert result_fingerprint(changed) != original
    assert result_fingerprint(replace(result, source_uri="x")) == original
    for changed in (
        replace(result, salaries=()),
        replace(result, document_key=None),
        replace(result, source_type="cas"),
        replace(result, source_type="pension_statement"),
    ):
        with pytest.raises(StatementValidationError):
            result_fingerprint(changed)
