"""Yearly passbooks of the Employees' Provident Fund, from the EPFO portal.

The passbook of a running year is printed again with more rows, so the saved
rows are compared with it and only the missing ones are added. The header also
prints personal details, which are never stored. The member number is used only
as a hash, to tell the accounts of two employers apart.
"""

import re
from datetime import date, datetime
from decimal import Decimal, localcontext

from book_keeper.investments.records import PassbookEntry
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

_MEMBER = r"[A-Z]{5}[0-9X]{17}"
_YEAR = r"EPF Passbook \[ Financial Year - ([0-9]{4})-([0-9]{4}) \]"
_COLUMNS = (
    (0, 0, "Particulars"),
    (0, 6, "Employee Balance"),
    (0, 7, "Employer Balance"),
    (0, 8, "Pension Balance"),
    (2, 0, "Wage Month"),
    (2, 1, "Transaction"),
    (2, 3, "Particulars"),
    (2, 6, "Contribution"),
    (3, 1, "Date"),
    (3, 2, "Type"),
    (3, 6, "Employee"),
    (3, 7, "Employer"),
    (3, 8, "Pension"),
)
_DUE = re.compile(r"Cont\. for (?:the )?Due-Month ([0-9]{6})")
_TRANSFER = re.compile(
    rf"(TRANSFER IN(?: - (?:SAME OFFICE|INTEREST AMOUNT ONLY))?)"
    rf" ?\(Old Member Id- ?: ?{_MEMBER} ?\)"
)
_CLAIM = re.compile(r"Claim(?: Against PARA [0-9A-Za-z() ]+)?")


def _amounts(row):
    """Return the employee, employer and pension amounts of a row."""
    values = tuple(number(cell) for cell in row[6:9])
    require(all(value >= 0 for value in values), "passbook_amount")
    return values


def _summary(row, label):
    """Read a line that has only a label and three amounts."""
    require(
        clean(row[0]).lower() == label.lower() and not any(row[1:6]),
        "passbook_line",
    )
    return _amounts(row)


def _entry(row):
    """Read one movement. Anything that is not known is refused."""
    wage_month = printed_date(f"01-{clean(row[0])}", "%d-%b-%Y")
    credited_on = printed_date(clean(row[1]), "%d-%m-%Y")
    text = clean(row[3])
    wages = [number(cell) for cell in row[4:6]]
    due, transfer = _DUE.fullmatch(text), _TRANSFER.fullmatch(text)
    if clean(row[2]) == "CR" and due:
        # Older passbooks print the year first.
        months = (f"{credited_on:%m%Y}", f"{credited_on:%Y%m}")
        require(due[1] in months, "passbook_due_month")
        require(wage_month < credited_on, "passbook_wage_month")
        kind, description = "deposit", "Contribution"
    elif clean(row[2]) == "CR" and transfer:
        kind, description = "transfer", transfer[1]
    elif clean(row[2]) == "DR" and _CLAIM.fullmatch(text):
        kind, description = "withdrawal", text
    else:
        require(False, "passbook_row")
    require(kind == "deposit" or not any(wages), "passbook_row")
    employee, employer, pension = _amounts(row)
    require(any((employee, employer, pension)), "passbook_row")
    return PassbookEntry(
        kind=kind,
        wage_month=wage_month if kind == "deposit" else None,
        credited_on=credited_on,
        description=description,
        employee=employee,
        employer=employer,
        pension=pension,
    )


def _total(entries, kind):
    """Add up one kind, for each of the three columns."""
    rows = [
        (entry.employee, entry.employer, entry.pension)
        for entry in entries
        if entry.kind == kind
    ]
    return (
        tuple(sum(column, Decimal(0)) for column in zip(*rows))
        or (Decimal(0),) * 3
    )


class EpfPassbookReader:
    reader_key = "epf_passbook"

    def can_read(self, context):
        pages = context.pdf_document.pdf.pages
        text = clean(pages[0].extract_text()) if pages else ""
        return (
            "Member Passbook" in text
            and re.search(_YEAR, text, re.ASCII) is not None
        )

    def read(self, context):
        require(self.can_read(context), "passbook_layout")
        pages = context.pdf_document.pdf.pages
        text = clean(" ".join(page.extract_text() or "" for page in pages))
        start, end = map(int, single(_YEAR, text))
        require(end == start + 1, "passbook_year")
        member = single(rf"Member ID/Name ({_MEMBER}) ?/", text)
        printed_at = self._printed_at(text)
        rows = [
            row
            for page in pages
            for table in page.extract_tables()
            for row in table
        ]
        with localcontext() as ctx:
            ctx.prec = 64
            entries, totals = self._read_rows(rows, start)
        first, last = date(start, 4, 1), date(end, 3, 31)
        require(
            all(first <= entry.credited_on <= last for entry in entries),
            "passbook_date",
        )
        require(printed_at.date() >= first, "passbook_printed_date")
        return StatementResult(
            self.reader_key,
            "EPFO",
            "epf_passbook",
            context.statement_input.source_uri,
            # The member number does not leave this reader.
            None,
            [],
            {
                "statement_period": [
                    first.isoformat(),
                    min(printed_at.date(), last).isoformat(),
                ],
                "account_group": document_key(
                    self.reader_key, member, "member"
                ),
                "financial_year": str(start),
                "printed_at": printed_at.isoformat(),
                # Employee, employer and pension. The pension part is not in
                # the balance, so it is kept only here.
                "totals": {
                    name: [str(value) for value in values]
                    for name, values in totals.items()
                },
            },
            # Each print is a document of its own, and can add rows.
            document_key=document_key(
                self.reader_key, member, str(start), printed_at.isoformat()
            ),
            passbook_entries=tuple(entries),
        )

    @staticmethod
    def _printed_at(text):
        printed = single(
            r"Printed On : ([0-9]{2}-[0-9]{2}-[0-9]{4}"
            r" [0-9]{2}:[0-9]{2}:[0-9]{2})",
            text,
        )
        day = printed_date(printed[:10], "%d-%m-%Y")
        try:
            time = datetime.strptime(printed[11:], "%H:%M:%S").time()
        except ValueError:
            require(False, "passbook_printed_date")
        return datetime.combine(day, time)

    @staticmethod
    def _read_rows(rows, start):
        """Read the whole table, then prove it with its own totals."""
        # Four header rows, the movements, and five lines of totals.
        require(
            len(rows) >= 9 and all(len(row) == 9 for row in rows),
            "passbook_table",
        )
        require(
            all(clean(rows[i][j]).endswith(name) for i, j, name in _COLUMNS),
            "passbook_columns",
        )
        before, after = f"31/03/{start}", f"31/03/{start + 1}"
        year = f"for the year [ {start} ]"
        opening = _summary(rows[1], f"OB Int. Updated upto {before}")
        printed = {
            name: _summary(row, label)
            for row, (name, label) in zip(
                rows[-5:],
                (
                    ("deposit", f"Total Contributions {year}"),
                    ("transfer", f"Total Transfer-Ins/VDRs {year}"),
                    ("withdrawal", f"Total Withdrawals {year}"),
                    ("interest", f"Int. Updated upto {after}"),
                    ("closing", f"Closing Balance as on {after}"),
                ),
                strict=True,
            )
        }
        entries = [_entry(row) for row in rows[4:-5]]
        for kind in ("deposit", "transfer", "withdrawal"):
            require(_total(entries, kind) == printed[kind], "passbook_total")
        closing = tuple(
            a + b + c - d + e
            for a, b, c, d, e in zip(
                opening,
                printed["deposit"],
                printed["transfer"],
                printed["withdrawal"],
                printed["interest"],
                strict=True,
            )
        )
        require(closing == printed["closing"], "passbook_closing")
        # Interest is zero until EPFO adds it, months after the year ends.
        if any(printed["interest"]):
            employee, employer, pension = printed["interest"]
            entries.append(
                PassbookEntry(
                    kind="interest",
                    wage_month=None,
                    credited_on=date(start + 1, 3, 31),
                    description="Interest of the year",
                    employee=employee,
                    employer=employer,
                    pension=pension,
                )
            )
        return entries, {"opening": opening, **printed}
