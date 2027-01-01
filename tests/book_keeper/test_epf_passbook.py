"""Provident fund passbooks. Every value here is invented."""

import json
from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from book_keeper.book_keeper import PERMANENT_FAILURES, failure_code
from book_keeper.database_writer.aurora_writer import (
    AuroraWriter,
    PassbookNotLinkedError,
    StatementPersistenceError,
    StatementRevisionConflict,
)
from book_keeper.database_writer.serialization import (
    record_batches,
    result_fingerprint,
    statement_fields,
)
from book_keeper.ingestion_models import StatementRevision
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import StatementValidationError
from tests.book_keeper.fake_database import FakeDatabase
from tests.book_keeper.investment_samples import investment_context
from tests.book_keeper.passbook_samples import (
    FULL,
    OTHER,
    PRIVATE,
    RUNNING,
    claim,
    deposit,
    passbook,
    transfer,
)

LATER = "05-04-2031 10:00:00"
LATEST = "05-09-2031 10:00:00"


def read(page):
    context = investment_context([page])
    registry = build_default_service()._reader_registry
    return registry.resolve(context).read(context)


def test_every_row_and_the_totals_are_read():
    result = read(
        passbook(
            [
                deposit(2030, 3, (1800, 550, 1250)),
                transfer("Apr-2030", "01-06-2030", (120000, 60000, 0)),
                transfer(
                    "May-2030",
                    "01-06-2030",
                    (900, 400, 0),
                    "TRANSFER IN - INTEREST\nAMOUNT ONLY",
                ),
                claim("Jun-2030", "21-07-2030", (5000, 0, 0)),
            ],
            opening=(1000, 500, 250),
            interest=(700, 300, 0),
            printed=LATEST,
        )
    )
    assert (result.reader_key, result.source_type) == ("epf_passbook",) * 2
    assert [
        (row.kind, row.wage_month, row.credited_on, int(row.employee))
        for row in result.passbook_entries
    ] == [
        ("deposit", date(2030, 3, 1), date(2030, 4, 1), 1800),
        ("transfer", None, date(2030, 6, 1), 120000),
        ("transfer", None, date(2030, 6, 1), 900),
        ("withdrawal", None, date(2030, 7, 21), 5000),
        ("interest", None, date(2031, 3, 31), 700),
    ]
    assert result.passbook_entries[0].pension == Decimal(1250)
    assert result.metadata["statement_period"] == ["2030-04-01", "2031-03-31"]
    assert result.metadata["totals"]["closing"] == ["119400", "61750", "1500"]


def test_a_running_year_ends_on_the_day_it_was_printed():
    result = read(passbook(RUNNING))
    assert len(result.passbook_entries) == 8
    assert result.metadata["statement_period"] == ["2030-04-01", "2030-12-05"]


def test_the_older_wording_and_a_pension_only_year_are_read():
    rows = [deposit(2030, 3, (0, 0, 1250), old_style=True)]
    (entry,) = read(passbook(rows)).passbook_entries
    assert (entry.employee, entry.employer, entry.pension) == (0, 0, 1250)


def test_a_table_that_continues_on_the_next_page_is_read_as_one():
    header, table, footer = passbook(FULL)
    context = investment_context(
        [[header, table[:9]], ["Page 2", table[9:], footer]]
    )
    result = build_default_service()._reader_registry.resolve(context)
    assert len(result.read(context).passbook_entries) == 12


def test_no_personal_detail_leaves_the_reader():
    page = passbook(
        [transfer("Apr-2030", "01-06-2030", (100, 50, 0), member=OTHER)]
    )
    result = read(page)
    written = json.dumps(
        [statement_fields(result), *record_batches(result.passbook_entries)]
    )
    assert result.account_identifier is None
    for value in PRIVATE:
        assert value not in written


def changed(row, column, value, rows=RUNNING):
    page = deepcopy(passbook(rows))
    page[1][row][column] = value
    return page


@pytest.mark.parametrize(
    "page",
    [
        pytest.param(changed(1, 6, "1"), id="opening balance"),
        pytest.param(changed(4, 6, "1,801"), id="amount"),
        pytest.param(changed(4, 8, "1,251"), id="pension amount"),
        pytest.param(changed(4, 6, "-1,800"), id="negative amount"),
        pytest.param(changed(4, 6, ""), id="no amount"),
        pytest.param(changed(-5, 6, "1"), id="total of contributions"),
        pytest.param(changed(-4, 6, "1"), id="total of transfers"),
        pytest.param(changed(-3, 6, "1"), id="total of withdrawals"),
        pytest.param(changed(-2, 6, "1"), id="interest"),
        pytest.param(changed(-1, 6, "1"), id="closing balance"),
        pytest.param(changed(4, 2, "DR"), id="type"),
        pytest.param(changed(4, 3, "Arrears"), id="unknown text"),
        pytest.param(
            changed(4, 3, "Cont. for Due-Month 052030"), id="due month"
        ),
        pytest.param(changed(4, 0, "Apr-2030"), id="wage month"),
        pytest.param(changed(4, 0, "Note"), id="unknown row"),
        pytest.param(changed(3, 6, "/\nEmployer"), id="columns"),
        pytest.param(
            changed(1, 0, "OB Int. Updated upto 31/03/2029"), id="first day"
        ),
        pytest.param(
            changed(-1, 0, "Closing Balance as on 31/03/2032"), id="last day"
        ),
        pytest.param(
            changed(-5, 0, "Total Contributions for the year [ 2029 ]"),
            id="year of a total",
        ),
        pytest.param(
            passbook([deposit(2029, 3)]), id="movement of another year"
        ),
        pytest.param(
            passbook([claim("Jun-2030", "01-07-2030", (0, 0, 0))]),
            id="empty movement",
        ),
        pytest.param(
            passbook(RUNNING, printed="31-03-2030 10:00:00"),
            id="printed before the year",
        ),
        pytest.param(
            passbook(RUNNING, printed="05-12-2030 25:00:00"), id="print time"
        ),
    ],
)
def test_a_passbook_that_does_not_add_up_is_refused(page):
    with pytest.raises(StatementValidationError):
        read(page)


def test_a_year_without_movements_is_refused():
    """There is nothing to save, and the next print has the first rows."""
    with pytest.raises(StatementValidationError):
        result_fingerprint(read(passbook([])))


@pytest.fixture
def database():
    return FakeDatabase()


@pytest.fixture
def save(database):
    writer = AuroraWriter(database.connect())
    digests = iter("123456789abcdef")

    def run(page):
        result = replace(read(page), pdf_sha256=next(digests) * 64)
        name = f"epf/{len(database.statements)}.pdf"
        receipt = writer.claim_statement(StatementRevision("b", name, "v1"))
        return writer.save_statement(receipt, result)

    return run


def test_a_newer_passbook_adds_only_the_missing_rows(database, save):
    assert save(passbook(RUNNING))
    first = deepcopy(database.provident)
    assert len(first) == 16
    # Four more months of two shares.
    assert save(passbook(FULL, printed=LATER))
    assert database.provident[:16] == first
    assert len(database.provident) == 24
    # The interest of the year is printed months later.
    assert save(passbook(FULL, interest=(900, 400, 0), printed=LATEST))
    assert [row["amount"] for row in database.provident[24:]] == [900, 400]
    assert database.statuses() == ["COMPLETED"] * 3


def test_the_same_print_is_saved_once(database, save):
    assert save(passbook(RUNNING))
    assert not save(passbook(RUNNING))
    assert database.statuses() == ["COMPLETED", "DUPLICATE"]
    # A later print without news is a new document without new rows.
    assert save(passbook(RUNNING, printed=LATER))
    assert len(database.provident) == 16


def test_an_older_print_can_arrive_late(database, save):
    assert save(passbook(FULL, printed=LATER))
    assert save(passbook(RUNNING))
    assert len(database.provident) == 24
    # It knows a row that the newer one does not have.
    extra = [*RUNNING[:2], deposit(2030, 5, (99, 50, 49)), *RUNNING[2:]]
    with pytest.raises(StatementRevisionConflict):
        save(passbook(extra, printed="06-12-2030 10:00:00"))
    assert len(database.provident) == 24


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param([deposit(2030, 3, (1, 1, 1)), *FULL[1:]], id="changed"),
        pytest.param(FULL[1:], id="gone"),
    ],
)
def test_a_changed_or_lost_row_waits_for_a_person(database, save, rows):
    save(passbook(RUNNING))
    saved = deepcopy(database.provident)
    with pytest.raises(StatementRevisionConflict):
        save(passbook(rows, printed=LATER))
    assert database.provident == saved


def test_equal_rows_are_all_kept(database, save):
    """A bonus can have the same month, date and amount as the salary."""
    save(passbook(RUNNING[:1]))
    save(passbook([RUNNING[0], RUNNING[0]], printed=LATER))
    assert len(database.provident) == 4


def test_two_employers_do_not_mix(database, save):
    save(passbook(RUNNING))
    save(passbook(RUNNING, member=OTHER))
    assert len(database.provident) == 32
    assert len({row["member_group"] for row in database.provident}) == 2


def test_a_pension_only_year_saves_no_balance(database, save):
    assert save(passbook([deposit(2030, 3, (0, 0, 1250))]))
    assert database.provident == []


@pytest.mark.parametrize("linked", [False, True], ids=["typed", "no date"])
def test_typed_rows_are_linked_first(database, save, linked):
    save(passbook(RUNNING[:1]))
    row = dict(database.provident[0], credited_on=None)
    if not linked:
        row |= {"member_group": None, "passbook_year": None}
    database.provident.append(row)
    with pytest.raises(PassbookNotLinkedError) as error:
        save(passbook(RUNNING, printed=LATER))
    assert failure_code(error.value) == "passbook_not_linked"
    assert isinstance(error.value, PERMANENT_FAILURES)
    assert len(database.provident) == 3


def test_an_unknown_answer_saves_nothing(database, save):
    database.fail("add_passbook_rows", response={"records": []})
    with pytest.raises(StatementPersistenceError):
        save(passbook(RUNNING))
    assert database.provident == []
    assert database.rollbacks == 1


def test_the_fingerprint_covers_every_row_and_rejects_mixed_results():
    result = read(passbook(RUNNING))
    original = result_fingerprint(result)
    first, *rest = result.passbook_entries
    for other in (
        replace(result, passbook_entries=tuple(rest)),
        replace(
            result,
            passbook_entries=(replace(first, pension=Decimal(1)), *rest),
        ),
        replace(result, metadata={**result.metadata, "totals": {}}),
    ):
        assert result_fingerprint(other) != original
    assert result_fingerprint(replace(result, source_uri="x")) == original
    for other in (
        replace(result, document_key=None),
        replace(result, source_type="cas"),
        replace(result, source_type="salary_slip"),
    ):
        with pytest.raises(StatementValidationError):
            result_fingerprint(other)
