"""Invented salary slips in the four printed layouts. No real values.

The PostgreSQL checks also use this module, and they run without pytest.
"""

LAYOUTS = ("columns", "cells", "wide", "lines")
CODE = "1234567"
PERSON = "SYNTHETIC PERSON"
EMPLOYER = "SAMPLE EMPLOYER LIMITED"
PRIVATE = (CODE, PERSON, EMPLOYER, "ABCDE1234F", "99887766554433")

EARNINGS = (
    ("Basic Salary", "50,000.00", "100,000.00"),
    ("House Rent Allowance", "20,000.00", "40,000.00"),
    ("Sample Award", "1,000.50", "1,000.50"),
)
DEDUCTIONS = (
    ("Employee PF", "6,000.00", "12,000.00"),
    ("Income Tax", "5,000.25", "10,000.50"),
)
TOTALS = ("71,000.50", "141,000.50"), ("11,000.25", "22,000.50")
NET = "60,000.25"


def _header(month, code):
    return "\n".join(
        (
            EMPLOYER,
            f"Payslip for the month of {month}",
            f"Employee Code : {code} Name : {PERSON}",
            "PAN : ABCDE1234F Bank Account No. : 99887766554433",
            "LOP** : 1.50",
        )
    )


def _columns(rows):
    return ["\n".join(column) for column in zip(*rows, strict=True)]


def _columns_layout():
    """Print one cell for each column, and the fund amounts below."""
    (label, amount, year), (label2, amount2, year2) = (
        _columns(EARNINGS),
        _columns(DEDUCTIONS),
    )
    (gross, gross_year), (taken, taken_year) = TOTALS
    head = ["Current\nMonth", "YTD*"]
    fund = [
        "Employee Contribution to PF\n(including VPF^^ if any)",
        "Employer Contribution to PF",
        "Total",
    ]
    return [
        [
            ["Earnings", *head, "Deductions", *head],
            [label, amount, year, label2, amount2, year2],
            [
                "Total Earnings",
                gross,
                gross_year,
                "Total Deductions",
                taken,
                taken_year,
            ],
            [f"Net Payable : Rs. {NET}\nNet Payable in Words : Rupees Only"]
            + [None] * 5,
            [fund[0], None, fund[1], None, fund[2], None],
            ["12,000.00", None, "9,000.00", None, "21,000.00", None],
        ]
    ]


def _cells_layout():
    """Print one cell for each value, below the personal details."""
    head = ["Current Month", "YTD*"]
    blank = ["", "", ""]
    return [
        [
            ["Employee Name", PERSON, None, "Grade", "", None],
            ["Earnings", *head, "Deductions", *head],
            [*EARNINGS[0], *DEDUCTIONS[0]],
            [*EARNINGS[1], *DEDUCTIONS[1]],
            [*EARNINGS[2], *blank],
            ["Total Earnings", *TOTALS[0], "Total Deductions", *TOTALS[1]],
            [f"Net Payable Rs. {NET}", *[None] * 5],
        ]
    ]


def _wide_layout():
    """Print one cell for each column, and net pay on the right."""
    head = ["Current Month", "YTD"]
    return [
        [
            ["Earnings", *head, "Deductions", *head],
            [*_columns(EARNINGS), *_columns(DEDUCTIONS)],
            ["Total Earnings", *TOTALS[0], "Total Deductions", *TOTALS[1]],
            [None, None, None, "Net Salary", NET, "119,000.00"],
        ]
    ]


def _lines_layout():
    """Print whole lines in two cells, and the employer's part below."""

    def lines(rows):
        return "\n".join(" ".join(row) for row in rows)

    return [
        [
            [EMPLOYER, None],
            ["Earning Current Month YTD", "Deduction Current Month YTD"],
            [lines(EARNINGS), lines(DEDUCTIONS)],
            [
                "Total Earning " + " ".join(TOTALS[0]),
                "Total Deduction " + " ".join(TOTALS[1]),
            ],
            ["", f"Net Salary {NET}"],
            ["Employer Contribution/ Other\nBenefits", None],
            [
                "Provident Fund Employer 6,000.00\n"
                "NPS Employer contribution 700.00",
                None,
            ],
        ]
    ]


def salary_pages(layout="cells", month="May 2025", code=CODE):
    """Return the pages of one slip, for the helpers of the other samples."""
    tables = {
        "columns": _columns_layout,
        "cells": _cells_layout,
        "wide": _wide_layout,
        "lines": _lines_layout,
    }[layout]()
    # The checks look for the totals in the text, as a real page prints them.
    footer = "Total Earnings and Total Deductions are for this month"
    return [[_header(month, code), *tables, footer]]
