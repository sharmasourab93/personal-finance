"""Salary slips, in four table layouts that share the same content.

This repository is public. Do not name an employer here, and do not add a pay
label that could point to one. An unknown label is stored without a category.
The names and numbers in the header are never stored.
"""

import re
from calendar import monthrange
from decimal import localcontext

from book_keeper.investments.checks import check_sum
from book_keeper.investments.records import SalaryEntry
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    number,
    printed_date,
    require,
    single,
)
from book_keeper.statement_readers.utils.document_identity import document_key

_TITLE = r"Payslip for the month of ([A-Z][a-z]+ [0-9]{4})"
_AMOUNT = r"-?[0-9][0-9,]*(?:\.[0-9]+)?"
_LINE = re.compile(rf"(\S.*?)\s+({_AMOUNT})\s+({_AMOUNT})")
_NET = re.compile(rf"Net (?:Payable|Salary)(?: :)?(?: Rs\.)? ({_AMOUNT})")
_UNPAID = re.compile(
    r"\bLOP(?:\*\*)? ?(?::|Current Month) ?([0-9]+\.[0-9]+)(?![0-9])"
)
_FUND_LABELS = (
    "Employee Contribution to PF (including VPF^^ if any)",
    "Employer Contribution to PF",
    "Total",
)
# Only labels that any employer could print.
_CATEGORIES = tuple(
    (name, re.compile(pattern))
    for name, pattern in (
        ("basic", r"basic(?: salary)?"),
        ("house_rent", r"house rent allowance|hra"),
        ("allowance", r".+ allowance|lta(?: taxable)?"),
        ("reimbursement", r".+ reimbursement"),
        ("bonus", r"(?:.+ )?bonus"),
        (
            "provident_fund",
            r"(?:(?:employee|voluntary|additional) )?(?:provident fund|pf)"
            r"(?: (?:deduction|employee|employer))?"
            r"|employer contribution to pf",
        ),
        (
            "pension",
            r"nps (?:contribution|employee|employer)(?: contribution)?"
            r"|eps employer",
        ),
        ("income_tax", r"income tax(?: deduction)?"),
        (
            "professional_tax",
            r"prof(?:ession|essional)? tax(?: (?:deduction|dedn))?",
        ),
        ("welfare_fund", r"labou?r welfare fund|lwf[- ]employee"),
    )
)


def category(label):
    """Return the category of a common label, or None."""
    text = clean(label).lower()
    for name, pattern in _CATEGORIES:
        if pattern.fullmatch(text):
            return name
    return None


def _lines(cells):
    """Split one side of a table row into label, amount and year to date.

    One layout prints a cell for each value, two print one cell for each
    column, and one prints a single cell with whole lines.
    """
    cells = [cell for cell in cells if cell is not None]
    if not any(map(clean, cells)):
        return []
    if len(cells) == 1:
        rows = []
        for line in cells[0].splitlines():
            match = _LINE.fullmatch(line.strip())
            require(match, "salary_line")
            rows.append(match.groups())
        return rows
    require(len(cells) == 3, "salary_columns")
    columns = [cell.splitlines() for cell in cells]
    require(len({len(column) for column in columns}) == 1, "salary_columns")
    return list(zip(*columns, strict=True))


def _is_heading(cells, name):
    text = clean(" ".join(cell or "" for cell in cells))
    return re.fullmatch(rf"{name}s? Current Month YTD\*?", text) is not None


def _pay_table(tables):
    """Find the table with both headings. Return it, its row and its split."""
    found = []
    for table in tables:
        for index, row in enumerate(table):
            for split in range(1, len(row)):
                if (
                    clean(row[split]).startswith("Deduction")
                    and _is_heading(row[:split], "Earning")
                    and _is_heading(row[split:], "Deduction")
                ):
                    found.append((table, index, split))
    require(len(found) == 1, "salary_table")
    return found[0]


def _entries(rows, kind, month):
    result = []
    for label, amount, year in rows:
        text = clean(label)
        require(text and not re.match(r"Total\b", text), "salary_line")
        result.append(
            SalaryEntry(
                month=month,
                kind=kind,
                category=category(text),
                description=text,
                amount=number(amount),
                year_to_date=number(year),
                raw_cells=(label, amount, year),
            )
        )
    return result


def _total(rows, name):
    require(
        len(rows) == 1
        and re.fullmatch(rf"Total {name}s?", clean(rows[0][0])) is not None,
        "salary_total",
    )
    return number(rows[0][1]), number(rows[0][2])


def _pay(tables, month):
    """Read the lines and totals, and return the rows printed below them."""
    table, start, split = _pay_table(tables)
    earnings, deductions = [], []
    # The rows after the totals are returned, so the index is used below.
    for index, row in enumerate(table[start + 1 :], start + 1):  # noqa: B007
        left, right = _lines(row[:split]), _lines(row[split:])
        if left and re.match(r"Total Earning", clean(left[0][0])):
            totals = _total(left, "Earning"), _total(right, "Deduction")
            break
        earnings += _entries(left, "earning", month)
        deductions += _entries(right, "deduction", month)
    else:
        require(False, "salary_total")
    require(earnings and deductions, "salary_line")
    return earnings, deductions, totals, table[index + 1 :]


def _net_pay(rows):
    matches = [
        value
        for row in rows
        for value in _NET.findall(clean(" ".join(c or "" for c in row)))
    ]
    require(len(matches) == 1, "salary_net")
    return number(matches[0])


def _employer(rows, month):
    """Read what the employer pays apart from the earnings, if printed."""

    def entry(label, amount, year, raw):
        return SalaryEntry(
            month=month,
            kind="employer",
            category=category(label),
            description=label,
            amount=amount,
            year_to_date=year,
            raw_cells=tuple(raw),
        )

    filled = [row for row in rows if any(map(clean, row))]
    result = []
    for row, below in zip(filled, [*filled[1:], None], strict=True):
        head = [clean(cell) for cell in row if cell is not None]
        if head[0] == _FUND_LABELS[0]:
            # A merged heading can be printed twice.
            require(below and set(head) == set(_FUND_LABELS), "salary_fund")
            values = [cell for cell in below if cell is not None]
            require(len(values) == len(head), "salary_fund")
            printed = {}
            for label, value in zip(head, values, strict=True):
                require(
                    printed.setdefault(label, value) == value, "salary_fund"
                )
            employee, employer, total = (
                number(printed[label]) for label in _FUND_LABELS
            )
            check_sum([employee, employer], total)
            label = _FUND_LABELS[1]
            result.append(
                entry(label, None, employer, (label, printed[label]))
            )
        elif head[0].startswith("Employer Contribution/ Other"):
            require(below and not any(map(clean, below[1:])), "salary_fund")
            for line in below[0].splitlines():
                match = re.fullmatch(rf"(\S.*?)\s+({_AMOUNT})", line.strip())
                require(match, "salary_fund")
                result.append(
                    entry(
                        clean(match[1]), number(match[2]), None, match.groups()
                    )
                )
    return result


class SalarySlipReader:
    reader_key = "salary_slip"

    def can_read(self, context):
        pages = context.pdf_document.pdf.pages
        text = clean(pages[0].extract_text()) if pages else ""
        return (
            re.search(_TITLE, text) is not None
            and "Employee Code" in text
            and re.search(r"Total Earnings?\b", text) is not None
            and re.search(r"Total Deductions?\b", text) is not None
        )

    def read(self, context):
        require(self.can_read(context), "salary_layout")
        pages = context.pdf_document.pdf.pages
        text = "\n".join(page.extract_text() or "" for page in pages)
        month = printed_date(single(_TITLE, text), "%B %Y")
        # Used only to tell employers and copies apart, as a hash.
        account = single(r"Employee Code ?:? ?([0-9]{4,12})\b", text)
        with localcontext() as ctx:
            ctx.prec = 64
            earnings, deductions, totals, rest = _pay(
                pages[0].extract_tables(), month
            )
            (gross, gross_year), (taken, taken_year) = totals
            check_sum([row.amount for row in earnings], gross)
            check_sum([row.amount for row in deductions], taken)
            net = _net_pay(rest)
            check_sum([gross, -taken], net)
            employer = _employer(rest, month)
            # A genuine slip can fail this check, so keep the month.
            matched = (
                sum(row.year_to_date for row in earnings) == gross_year
                and sum(row.year_to_date for row in deductions) == taken_year
            )
        unpaid = _UNPAID.search(text)
        last = monthrange(month.year, month.month)[1]
        return StatementResult(
            self.reader_key,
            "Employer",
            "salary_slip",
            context.statement_input.source_uri,
            # The employee number does not leave this reader.
            None,
            [],
            {
                "statement_period": [
                    month.isoformat(),
                    month.replace(day=last).isoformat(),
                ],
                "employer_group": document_key(
                    self.reader_key, account, "employer"
                ),
                "total_earnings": str(gross),
                "total_deductions": str(taken),
                "net_pay": str(net),
                "total_earnings_ytd": str(gross_year),
                "total_deductions_ytd": str(taken_year),
                "year_to_date_check": "MATCHED" if matched else "MISMATCH",
                "unpaid_days": unpaid and unpaid[1],
            },
            document_key=document_key(
                self.reader_key, account, month.isoformat()
            ),
            salaries=(*earnings, *deductions, *employer),
        )
