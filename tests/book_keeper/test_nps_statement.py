"""Read invented pension statements, and refuse every inconsistent one."""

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
from tests.book_keeper.fake_database import FakeDatabase
from tests.book_keeper.investment_samples import (
    investment_context,
    render_pdf,
)
from tests.book_keeper.pension_samples import (
    ACCOUNT,
    PERSON,
    alter,
    annual,
    pension_pages,
    recent_pages,
)


def read(pages):
    context = investment_context(pages)
    registry = build_default_service()._reader_registry
    return registry.resolve(context).read(context)


def test_both_tiers_are_read():
    result = read(pension_pages())
    assert (result.reader_key, result.source_type) == (
        "nps_statement",
        "pension_statement",
    )
    assert result.account_identifier == ACCOUNT
    assert [
        (r.kind, r.tier, r.scheme, r.as_of.day, r.amount, r.units, r.nav)
        for r in result.pensions
    ] == [
        ("receipt", 1, None, 9, D(1000), None, None),
        ("allotment", 1, "E", 9, D(750), D(50), D(15)),
        ("allotment", 1, "C", 9, D(250), D(10), D(25)),
        ("charge", 1, "E", 20, D(-3), D("-0.2"), D(15)),
        ("charge", 1, "C", 20, D(-1), D("-0.04"), D(25)),
        ("holding", 1, "E", 31, D("2396.80"), D("149.8"), D(16)),
        ("holding", 1, "C", 31, D("1298.96"), D("49.96"), D(26)),
        ("receipt", 2, None, 12, D(500), None, None),
        ("allotment", 2, "E", 12, D(500), D(25), D(20)),
        ("holding", 2, "E", 31, D(475), D(25), D(19)),
    ]
    receipt = result.pensions[0]
    assert (receipt.employee_amount, receipt.employer_amount) == (0, 1000)
    # Keep the printed scale.
    assert str(result.pensions[1].units) == "50.0000"

    metadata = result.metadata
    assert metadata["statement_period"] == ["2026-01-01", "2026-01-31"]
    assert metadata["frequency"] == "monthly"
    first, second = metadata["tiers"]
    assert first["nav_date"] == "2026-01-30"
    assert first["opening_units"] == {"E": "100.0000", "C": "40.0000"}
    assert first["summary"]["charges"] == "4.00"
    assert first["changes"] == []
    assert second["summary"]["gain"] == "-25.00"
    assert second["changes"] == [["15-Jan-26", "Tier-2", "SUBSCRIBER SHIFT"]]


def test_personal_details_and_the_generation_time_are_not_kept():
    result = read(pension_pages())
    kept = json.dumps(
        [result.metadata, [asdict(r) for r in result.pensions]], default=str
    )
    for text in (PERSON, "STREET", ACCOUNT, "10:00", "01-Jan-20"):
        assert text not in kept
    assert PERSON not in repr(result)


def test_optional_parts():
    single = read(pension_pages(second=False))
    assert {row.tier for row in single.pensions} == {1}
    quiet = read(pension_pages(contributed=False))
    assert [r.kind for r in quiet.pensions if r.tier == 2] == ["holding"]
    # A table can continue between the two rows of one movement.
    whole, split = read(pension_pages()), read(pension_pages(split=True))
    assert split == whole


@pytest.mark.parametrize("split", [False, True])
def test_a_rendered_pdf_gives_the_same_result(split):
    pages = pension_pages(split=split)
    source = StatementInput("renamed.pdf", render_pdf(pages))
    with PdfDocumentReader().open(source) as document:
        context = StatementContext(source, document)
        registry = build_default_service()._reader_registry
        result = registry.resolve(context).read(context)
    expected = read(pages)
    assert result.metadata == expected.metadata
    assert result_fingerprint(result) == result_fingerprint(expected)


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        # The rows of the statement no longer agree with each other.
        ("50.0000", "50.0001", "total mismatch"),
        ("149.8000", "149.8001", "pension_holding_units"),
        ("(4.00)", "(4.01)", "total mismatch"),
        ("3695.76", "3695.77", "total mismatch"),
        ("695.76", "695.77", "total mismatch"),
        ("750.00", "750.01", "pension_receipts"),
        ("750.00", "750.02", "pension_price"),
        ("2396.80", "2396.82", "pension_price"),
        ("For December, 2025", "For November, 2025", "pension_receipts"),
        ("500.00", "500.01", "total mismatch"),
        # Rows that nobody has reviewed.
        (
            "By Contribution for December,2025",
            "To Unit Redemption",
            "pension_movement",
        ),
        ("Billing for Q3, 2025-2026", "Correction", "pension_movement"),
        ("For December, 2025", "Withdrawal", "pension_contribution"),
        ("(0.2000)", "0.2000", "pension_direction"),
        ("(4.00)", "", "pension_charge"),
        ("20-Jan-26", "20-Feb-26", "pension_movement"),
        ("20-Jan-26", "08-Jan-26", "pension_movement"),
        ("50.0000", "", "investment_number"),
        # Layouts and identities that are not known.
        ("Units", "Quantity", "pension_transaction_head"),
        ("Uploaded By", "Received By", "pension_repeated_table"),
        ("Particulars", "Details", "pension_table"),
        ("Total Withdrawal", "Total Paid", "pension_summary"),
        ("Jan 31, 2026 (in Rs)", "Jan 30, 2026 (in Rs)", "summary_date"),
        ("30-Jan-26", "23-Jan-26", "pension_nav_date"),
        ("30-Jan-26", "02-Feb-26", "pension_nav_date"),
        (ACCOUNT, "12345", "pension_account"),
        ("Tier II Status", "Tier II State", "pension_sections"),
        ("Active", "Frozen", "pension_tier_status"),
        ("Active", "Not Activated", "pension_sections"),
        ("To Jan 31, 2026", "To Jan 30, 2026", "pension_sections"),
        ("SUBSCRIBER SHIFT", "", "pension_changes"),
        ("No change affected", "One change affected", "pension_changes"),
    ],
)
def test_a_changed_statement_is_refused(old, new, code):
    with pytest.raises(StatementValidationError, match=code):
        read(alter(pension_pages(), old, new))


def test_missing_and_mixed_pages_are_refused():
    pages = pension_pages()
    other = alter(pages, ACCOUNT, "210987654321", every=True)
    for broken, code in (
        (alter(pages, "SCHEME C", "SCHEME X", every=True), "pension_scheme"),
        (alter(pages, "SCHEME C", "SCHEME E", every=True), "pension_scheme"),
        (pages[:4], "pension_sections"),
        ([pages[0], *pages[2:]], "pension_missing_table"),
        ([*pages[:2], *pages[1:]], "pension_repeated_table"),
        ([*pages[:4], *other[4:]], "pension_sections"),
    ):
        with pytest.raises(StatementValidationError, match=code):
            read(broken)
    for start, end in (("Jan 02", "Jan 31"), ("Jan 01", "Feb 28")):
        partial = alter(
            pages, "Jan 01, 2026 To", start + ", 2026 To", every=True
        )
        partial = alter(partial, "To Jan 31", "To " + end, every=True)
        with pytest.raises(StatementValidationError, match="pension_period"):
            read(partial)
    # A continued table must have the same columns.
    split = pension_pages(split=True)
    split[2] = [[row[:-1] for row in split[2][0]]]
    with pytest.raises(StatementValidationError, match="pension_continued"):
        read(split)


def test_copies_are_saved_once_and_corrections_are_held():
    database = FakeDatabase()
    writer = AuroraWriter(database.connect())

    def save(name, pages, digest):
        claim = writer.claim_statement(StatementRevision("b", name, "v1"))
        result = replace(read(pages), pdf_sha256=digest * 64)
        return writer.save_statement(claim, result)

    pages = pension_pages()
    assert save("one/1_Mar2026.pdf", pages, "a")
    # The statement of the year has the same filename and repeats the rows.
    assert save("two/1_Mar2026.pdf", annual(pages), "b")
    assert len(database.investments) == 20
    assert {row["table"] for row in database.investments} == {
        "source.pension_source_tracker"
    }
    again = alter(pages, "10:00 AM", "11:00 AM", every=True)
    assert not save("three/1_Mar2026.pdf", again, "c")
    renamed = alter(pages, "PENSION FUND", "NEW FUND", every=True)
    with pytest.raises(StatementRevisionConflict):
        save("four/1_Mar2026.pdf", renamed, "d")
    assert len(database.investments) == 20


def test_an_annual_statement_has_its_own_identity():
    month, year = read(pension_pages()), read(annual(pension_pages()))
    assert year.metadata["frequency"] == "annual"
    # Each stored row says which type of statement printed it.
    assert {row.frequency for row in year.pensions} == {"annual"}
    assert {row.frequency for row in month.pensions} == {"monthly"}
    assert year.metadata["statement_period"] == ["2025-04-01", "2026-03-31"]
    assert year.document_key != month.document_key
    assert year.metadata["account_group"] == month.metadata["account_group"]
    assert year.pensions[-1].as_of == date(2026, 3, 31)


def test_the_fingerprint_covers_every_row_and_rejects_mixed_results():
    result = read(pension_pages())
    original = result_fingerprint(result)
    first = result.pensions[0]
    for changed in (
        replace(result, pensions=result.pensions[1:]),
        replace(
            result,
            pensions=(replace(first, raw_cells=("x",)), *result.pensions[1:]),
        ),
        replace(result, metadata={**result.metadata, "frequency": "annual"}),
    ):
        assert result_fingerprint(changed) != original
    assert result_fingerprint(replace(result, source_uri="x")) == original
    for changed in (
        replace(result, pensions=()),
        replace(result, document_key=None),
        replace(result, source_type="cas"),
    ):
        with pytest.raises(StatementValidationError):
            result_fingerprint(changed)


def test_the_layout_of_2026_gives_the_same_rows():
    old, new = read(pension_pages()), read(recent_pages())
    assert new.document_key == old.document_key

    def rows(result):
        return [
            (r.kind, r.scheme, r.as_of, r.amount, r.units, r.nav)
            for r in result.pensions
            if r.tier == 1
        ]

    assert rows(new) == rows(old)
    assert [r.kind for r in new.pensions if r.tier == 2] == ["holding"]
    # The name of the fund is stored as printed, with how units are bought.
    assert {r.scheme_name for r in new.pensions} == {
        None,
        "NPS TRUST- A/C SAMPLE SCHEME E - TIER I POP",
        "NPS TRUST- A/C SAMPLE SCHEME C - TIER I POP",
        "NPS TRUST- A/C SAMPLE SCHEME E - TIER II DIRECT",
    }
    first = new.metadata["tiers"][0]
    assert first["nav_date"] is None
    assert first["opening_units"] == {"E": "100.0000", "C": "40.0000"}
    quiet = read(recent_pages(charged=False))
    assert "charge" not in {r.kind for r in quiet.pensions}


@pytest.mark.parametrize("split", [False, True])
def test_the_layout_of_2026_as_a_pdf(split):
    pages = recent_pages(split=split)
    source = StatementInput("renamed.pdf", render_pdf(pages))
    with PdfDocumentReader().open(source) as document:
        context = StatementContext(source, document)
        registry = build_default_service()._reader_registry
        result = registry.resolve(context).read(context)
    assert result_fingerprint(result) == result_fingerprint(
        read(recent_pages())
    )


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ("50.0000", "50.0001", "total mismatch"),
        ("750.00", "750.02", "pension_price"),
        ("750.00", "750.01", "pension_receipts"),
        ("(3.00)", "(3.01)", "pension_charge_total"),
        ("4.00", "5.00", "pension_charge_total"),
        ("2,396.80", "2,396.81", "total mismatch"),
        ("Billing for Q3, 2025-2026", "Correction", "pension_movement"),
        ("09-Jan-26", "10-Jan-26", "pension_receipts"),
        ("20-Jan-26", "21-Jan-26", "pension_movement"),
        ("Opening Balance", "Balance", "pension_balance"),
        ("Description", "Details", "pension_table"),
        ("NAV ( N )", "NAV", "pension_table"),
        ("Tier I Status", "Tier I State", "pension_tier_status"),
        ("TIER I POP", "TIER I OTHER", "pension_scheme"),
    ],
)
def test_a_changed_statement_of_2026_is_refused(old, new, code):
    pages = recent_pages()
    if old.startswith("TIER"):
        # The first match is in the choice of schemes, which is only kept.
        pages[1:2] = alter(pages[1:2], old, new)
    else:
        pages = alter(pages, old, new)
    with pytest.raises(StatementValidationError, match=code):
        read(pages)


def test_layouts_and_schemes_are_not_mixed():
    old, new = pension_pages(second=False), recent_pages()
    both = [*old[:2], new[1], *old[2:]]
    with pytest.raises(StatementValidationError, match="repeated_table"):
        read(both)
    # A scheme table that is missing leaves a holding without movements.
    pages = recent_pages()
    del pages[1][-1]
    with pytest.raises(StatementValidationError, match="pension_scheme"):
        read(pages)
