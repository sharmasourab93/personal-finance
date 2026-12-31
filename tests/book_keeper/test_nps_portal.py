"""Synthetic NPS portal statement with three schemes and one contribution."""

from copy import deepcopy

import pytest

from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import StatementValidationError
from tests.book_keeper.investment_samples import investment_context
from tests.book_keeper.pension_samples import ACCOUNT, scheme


def portal_pages():
    names = [scheme(letter, "I").replace("\n", " ") for letter in "ECG"]
    first = [
        "NPS TRANSACTION STATEMENT\nApril 01, 2026 to June 30, 2026\n"
        "NPS Transaction Statement for\nTier I Account\n"
        f"PRAN {ACCOUNT}\nInvestment Summary\nTotal Notional intermediary\n"
        "(A) (B) (C) D=(A-B)+C E\n₹ 60 1 ₹ 30 ₹ 0 ₹ 30 ₹ 0\nInvestment Details",
        [["", "", "", "Tier I Status", "Active"]],
        [["Scheme", name, ""] for name in names],
        [["(A)", "", "(B)", "(C)", "D=(A-B)+C", "E"]],
        [
            [
                "Particulars",
                "Scheme wise Value of your Holdings(Investments) (in ₹) (E = U * N)",
                "Total Units ( U )",
                "NAV as on 30-Jun-2026 ( N )",
            ],
            *[[name, "20", "2", "10"] for name in names],
        ],
    ]
    second = [
        "Changes made during the selected period\nNo change affected in this period\n"
        "Contribution/Redemption Details during the selected period\nContribution\n"
        "Date Particulars Uploaded By Employee Employer's Total Contribution Contribution",
        [["01-May-\n2026", "For April, 2026", "Sample", "12", "18", "30"]],
    ]
    third = ["Transaction Details\n" + "\n".join(names)]
    for _ in names:
        third.append(
            [
                ["Date", "Description", "Amount (in ₹)", "NAV", "Units"],
                ["01-Apr-2026", "Opening Balance", "", "", "1"],
                [
                    "01-May-2026",
                    "By Contribution for April, 2026",
                    "10",
                    "10",
                    "1",
                ],
                ["30-Jun-2026", "Closing Balance", "", "", "2"],
            ]
        )
    notes = [["", ""] for _ in range(3)] + [["View More", ""]]
    return [first, second, third, ["Notes", notes]]


def read(pages):
    ctx = investment_context(pages)
    return build_default_service()._reader_registry.resolve(ctx).read(ctx)


def test_portal_uses_actual_period_and_tier():
    result = read(portal_pages())
    assert result.metadata["statement_period"] == ["2026-04-01", "2026-06-30"]
    assert result.metadata["frequency"] == "ytd"
    assert len(result.pensions) == 7
    assert {(row.frequency, row.tier) for row in result.pensions} == {
        ("ytd", 1)
    }
    assert result.pensions[0].raw_cells[0] == "01-May-\n2026"


@pytest.mark.parametrize(
    "change",
    ["period", "scheme", "unknown", "closing", "receipt", "total", "extra"],
)
def test_portal_refuses_inconsistent_evidence(change):
    pages = portal_pages()
    if change == "period":
        pages[0][0] = pages[0][0].replace("June 30, 2026", "June 30, 2027")
    elif change == "scheme":
        pages[2][0] = "Transaction Details"
    elif change == "unknown":
        pages[2][1][2][1] = "Other"
    elif change == "closing":
        pages[2][1][-1][-1] = "3"
    elif change == "receipt":
        pages[1][1][0][-1] = "31"
    elif change == "total":
        pages[0][0] = pages[0][0].replace("₹ 60", "₹ 62")
    else:
        pages[1].append(deepcopy(pages[1][1]))
    with pytest.raises(StatementValidationError):
        read(pages)


def tier_two_pages():
    base = scheme("E", "II").replace("\n", " ")
    old, new = base + " POP", base + " DIRECT"
    first = [
        "NPS TRANSACTION STATEMENT\nApril 01, 2026 to June 30, 2026\n"
        "NPS Transaction Statement for Tier II Account\n"
        f"PRAN {ACCOUNT}\nScheme 1 {new} 100.00%\n"
        "Investment Summary\nTotal Notional intermediary\n"
        "(A) (B) (C) D=(A-B)+C E\n₹ 40 1 ₹ 30 ₹ 0 ₹ 10 ₹ 15\nInvestment Details\n"
        "Changes made during the selected period\nNo change affected in this period",
        [["", "", "", "Tier II Status", "Active", ""]],
        portal_pages()[0][3],
        [portal_pages()[0][4][0], [new, "40", "8", "5"]],
    ]
    header = ["Date", "Description", "Amount (in ₹)", "NAV", "Units"]
    second = [
        "Contribution/Redemption Details during the selected period Contribution "
        "Date Particulars Uploaded By Employee Employer's Total Contribution "
        "Contribution (₹) (₹) (₹) No change affected in this period\n"
        f"Transaction Details\n{old}\n{new}\nNotes",
        [
            header,
            ["01-Apr-2026", "Opening balance", "", "", "10"],
            ["03-Apr-2026", "Billing for Q4, 2025-2026", "(10)", "10", "(1)"],
            [
                "10-Apr-2026",
                "Scheme change as per sample rule (test)",
                "(90)",
                "10",
                "(9)",
            ],
            ["30-Jun-2026", "Closing Balance", "", "", "0"],
        ],
        [
            header,
            ["01-Apr-2026", "Opening balance", "", "", "0"],
            [
                "10-Apr-2026",
                "Credit of units in Direct scheme Credit of units as per sample rule test",
                "90",
                "10",
                "9",
            ],
            ["20-Jun-2026", "Billing for Q1, 2026-2027", "(5)", "5", "(1)"],
            ["30-Jun-2026", "Closing Balance", "", "", "8"],
        ],
        portal_pages()[3][1],
    ]
    return [first, second]


def test_tier_two_is_separate_and_preserves_tier_one_key():
    from book_keeper.statement_readers.utils.document_identity import (
        document_key,
    )

    first = read(portal_pages())
    second = read(tier_two_pages())
    assert first.document_key == document_key(
        first.reader_key, ACCOUNT, *first.metadata["statement_period"], "ytd"
    )
    assert first.document_key != second.document_key
    assert first.metadata["account_group"] == second.metadata["account_group"]
    assert second.document_key == read(tier_two_pages()).document_key
    assert [x.kind for x in second.pensions] == [
        "charge",
        "switch_out",
        "switch_in",
        "charge",
        "holding",
    ]
    assert all(x.tier == 2 for x in second.pensions)
    assert second.pensions[1].amount + second.pensions[2].amount == 0


@pytest.mark.parametrize(
    "change",
    ["date", "reason", "amount", "closing", "charge", "extra", "scheme"],
)
def test_reject_invalid_tier_two(change):
    pages = tier_two_pages()
    _, old, new, _ = pages[1]
    if change == "date":
        new[2][0] = "11-Apr-2026"
    elif change == "reason":
        old[3][1] = "Other"
    elif change == "amount":
        new[2][2:4] = ["99", "11"]
    elif change == "closing":
        old[-1][-1] = "1"
    elif change == "charge":
        new[3][1] = "Withdrawal"
    elif change == "extra":
        old.insert(2, old[2])
    else:
        pages[1][0] = pages[1][0].replace(" POP", " DIRECT")
    with pytest.raises(StatementValidationError):
        read(pages)


def year_pages():
    """A year in which scheme A is merged into scheme C in January."""
    names = [scheme(letter, "I").replace("\n", " ") for letter in "ECA"]
    pages = portal_pages()
    pages[0][0] = (
        pages[0][0]
        .replace("June 30, 2026", "March 31, 2027")
        .replace("₹ 60 1 ₹ 30 ₹ 0 ₹ 30 ₹ 0", "₹ 80 2 ₹ 50 ₹ 0 ₹ 30 ₹ 0")
    )
    pages[0][2] = [["Scheme", name, ""] for name in names[:2]]
    pages[0][4] = [
        [*pages[0][4][0][:3], "NAV as on 31-Mar-2027 ( N )"],
        [names[0], "30", "3", "10"],
        [names[1], "50", "5", "10"],
    ]
    pages[1][0] = pages[1][0].replace(
        "No change affected in this period",
        "Date Tier Type Transaction Type\nSUBSCRIBER SHIFT\n"
        "06-Apr-2026 Tier-1 Subscriber Shifting From ::UOS To :=>Corporate.",
    )
    pages[1][1].append(
        ["01-Feb-\n2027", "For January, 2027", "Sample", "0", "20", "20"]
    )
    header = ["Date", "Description", "Amount (in ₹)", "NAV", "Units"]
    opening = ["01-Apr-2026", "Opening balance", "", "", "1"]
    paid = ["01-May-2026", "By Contribution for April, 2026", "10", "10", "1"]
    later = ["01-Feb-2027", "By Contribution for January, 2027"]
    out = "Transfer of units due to merger of Scheme A with Scheme C"
    into = "Units credited due to merger of Scheme A with Scheme C"
    third = [
        "Transaction Details\n" + "\n".join(names),
        [
            header,
            opening,
            paid,
            [*later, "10", "10", "1"],
            ["31-Mar-2027", "Closing Balance", "", "", "3"],
        ],
        # This table continues on the next page.
        [header, opening, paid, ["", None, None, None, None]],
    ]
    fourth = [
        "",
        [
            ["17-Jan-2027", into, "20", "10", "2"],
            [*later, "10", "10", "1"],
            ["31-Mar-2027", "Closing Balance", "", "", "5"],
        ],
        [
            header,
            opening,
            paid,
            ["16-Jan-2027", out, "(20)", "10", "(2)"],
            ["31-Mar-2027", "Closing Balance", "", "", "0"],
        ],
        pages[3][1],
    ]
    return [pages[0], pages[1], third, fourth]


def test_year_with_a_merged_scheme():
    result = read(year_pages())
    assert result.metadata["statement_period"] == ["2026-04-01", "2027-03-31"]
    assert result.metadata["frequency"] == "annual"
    assert {(e.frequency, e.tier) for e in result.pensions} == {("annual", 1)}
    moved = [e for e in result.pensions if e.kind.startswith("switch")]
    assert [(e.kind, e.scheme, int(e.units)) for e in moved] == [
        ("switch_out", "A", -2),
        ("switch_in", "C", 2),
    ]
    assert [e.scheme for e in result.pensions if e.kind == "holding"] == [
        "E",
        "C",
    ]
    assert result.metadata["tiers"][0]["changes"] == [
        ["06-Apr-2026", "Tier-1", "Subscriber Shifting"]
    ]
    # The emailed statement of the same year has the same identity.
    from book_keeper.statement_readers.utils.document_identity import (
        document_key,
    )

    assert result.document_key == document_key(
        result.reader_key, ACCOUNT, "2026-04-01", "2027-03-31", "annual"
    )


@pytest.mark.parametrize(
    "change",
    [
        "one leg",
        "amounts",
        "names",
        "dates",
        "units left",
        "missing row",
        "row after",
        "other change",
        "unfinished",
        "total",
        "tier",
    ],
)
def test_year_refuses_inconsistent_evidence(change):
    pages = year_pages()
    equity, (*_, into), merged = pages[2][1], pages[3][1][:1], pages[3][2]
    if change == "one leg":
        del pages[3][1][0]
    elif change == "amounts":
        into[2:4] = ["22", "11"]
    elif change == "names":
        into[1] = into[1].replace("Scheme A", "Scheme G")
    elif change == "dates":
        into[0] = "27-Jan-2027"
    elif change == "units left":
        merged[1][-1] = "2"
        merged[-1][-1] = "1"
    elif change == "missing row":
        del equity[3]
        equity[-1][-1] = "2"
    elif change == "row after":
        # The merged scheme cannot have missed a row from before its merger.
        del merged[2]
        merged[1][-1] = "2"
    elif change == "other change":
        pages[1][0] = pages[1][0].replace(
            "Subscriber Shifting", "Scheme Change"
        )
    elif change == "unfinished":
        pages[2][2].append(["31-Mar-2027", "Closing Balance", "", "", "2"])
    elif change == "total":
        pages[0][0] = pages[0][0].replace("₹ 80", "₹ 82")
    else:
        pages[0][0] += "\nTier II"
    with pytest.raises(StatementValidationError):
        read(pages)
