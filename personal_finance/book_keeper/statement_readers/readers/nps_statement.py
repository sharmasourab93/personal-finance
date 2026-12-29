"""National Pension System statements, monthly and annual, from Protean.

Each active tier has its own section. The header also prints personal details,
which are never stored. Only the account number is read from it.
"""

import re
from calendar import monthrange
from datetime import date, timedelta
from decimal import localcontext

from book_keeper.investments.checks import check_sum
from book_keeper.investments.pension import (
    check_priced,
    check_receipts,
    check_totals,
    check_units,
)
from book_keeper.investments.records import PensionEntry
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

_DATE = re.compile(r"[0-9]{2}-[A-Z][a-z]{2}-[0-9]{2}")
_DAY = r"[A-Z][a-z]{2} [0-9]{2}, ?[0-9]{4}"
_TIERS = {"I": 1, "II": 2}
_NAV_AGE = timedelta(days=7)
_NO_CHANGE = "No change affected in this period."
_MONTH = (
    r"(?:January|February|March|April|May|June|July|August|September|October"
    r"|November|December), ?[0-9]{4}"
)
# A withdrawal, switch or correction matches none of these and is refused.
_RECEIPT = re.compile(
    rf"For {_MONTH}|By Voluntary Contributions|Tier-2 Contribution"
)
_ALLOTMENT = re.compile(
    rf"By Contribution for {_MONTH}|By Voluntary Contributions"
    r"|Tier-2 Contribution"
)
_CHARGE = re.compile(r"Billing for Q[1-4], [0-9]{4}-[0-9]{4}")
_SCHEME = re.compile(r"\S.* SCHEME ([ECGA]) - TIER (I{1,2})")
_CONTRIBUTION_HEAD = [
    ["Date", "Particulars", "Uploaded By", "Contribution", "", ""],
    [
        "",
        "",
        "",
        "Employee Contribution (Rs)",
        "Employer's Contribution (Rs)",
        "Total (Rs)",
    ],
]
_CHARGE_COLUMN = (
    "Withdrawal/ deduction in units towards intermediary charges (Rs)"
)
# The start of each heading in the investment summary, and its metadata name.
_SUMMARY = {
    "Value of your Holdings": "value",
    "No of Contributions": "contribution_count",
    "Total Contribution": "contributed",
    "Total Withdrawal": "withdrawn",
    "Total Notional": "gain",
    "Withdrawal/ deduction": "charges",
}


def _table_name(table):
    """Name one table from its heading. An unknown table is refused."""
    head = [clean(cell) for cell in table[0]]
    if head[0] == "PRAN":
        return "identity"
    if head[0].startswith("Scheme Choice :"):
        return "preference"
    if head[0].startswith("Value of your Holdings"):
        return "summary"
    if head[:2] == ["Particulars", "References"]:
        return "holdings"
    if head == ["Date", "Tier Type", "Transaction Type"]:
        return "changes"
    if head[:3] == ["Date", "Particulars", "Uploaded By"]:
        return "contributions"
    if head[:2] == ["Date", "Particulars"]:
        return "transactions"
    if re.fullmatch(r"Tier I{1,2} Nominee Name/s.*", head[0]):
        return "nominee"
    if head[0] == "Intermediary":
        return "fees"
    require(False, "pension_table")


def _sections(pages):
    """Collect the tables of each tier, joining those split over two pages."""
    sections = []
    for page in pages:
        text = page.extract_text() or ""
        heading = re.findall(
            r"NPS Transaction Statement for Tier (I{1,2}) Account", text
        )
        require(len(heading) <= 1 and (heading or sections), "pension_section")
        if heading:
            section = {"tier": _TIERS[heading[0]], "text": "", "tables": {}}
            section["period"] = single(rf"({_DAY}) To ({_DAY})", text)
            sections.append(section)
            last = None
        section["text"] += "\n" + text
        tables = section["tables"]
        for position, table in enumerate(page.extract_tables()):
            first = clean(table[0][0])
            if (
                position == 0
                and last in ("contributions", "transactions")
                and (not first or _DATE.fullmatch(first))
            ):
                require(
                    len(table[0]) == len(tables[last][0]), "pension_continued"
                )
                tables[last] += table
                continue
            last = _table_name(table)
            require(last not in tables, "pension_repeated_table")
            tables[last] = list(table)
    return sections


def _identity(section):
    """Return the account number and the tiers that need a section."""
    table = section["tables"].get("identity", [])
    cells = [
        (clean(row[i]), clean(row[i + 1]))
        for row in table
        for i in (0, 2)
        if len(row) == 4
    ]
    account = [value for label, value in cells if label == "PRAN"]
    require(
        len(account) == 1 and re.fullmatch(r"[0-9]{12}", account[0]),
        "pension_account",
    )
    active = set()
    for name, tier in _TIERS.items():
        status = [v.lower() for k, v in cells if k == f"Tier {name} Status"]
        require(
            len(status) == 1 and status[0] in ("active", "not activated"),
            "pension_tier_status",
        )
        if status[0] == "active":
            active.add(tier)
    return account[0], active


def _period(printed):
    start, end = (
        printed_date(day.replace(", ", ","), "%b %d,%Y") for day in printed
    )
    if (start.month, start.day, end) == (4, 1, date(start.year + 1, 3, 31)):
        return start, end, "annual"
    last = monthrange(start.year, start.month)[1]
    require(
        start.day == 1 and end == start.replace(day=last), "pension_period"
    )
    return start, end, "monthly"


def _schemes(cells, tier):
    """Read each scheme heading as its letter and printed name."""
    schemes = []
    for cell in cells:
        name = clean(cell)
        match = _SCHEME.fullmatch(name)
        require(match and _TIERS[match[2]] == tier, "pension_scheme")
        schemes.append((match[1], name))
    letters = [letter for letter, _ in schemes]
    require(letters and len(set(letters)) == len(letters), "pension_scheme")
    return schemes


def _holdings(table, tier, end, frequency):
    require(
        len(table) == 4
        and [clean(row[1]) for row in table]
        == ["References", "E=U*N", "U", "N"]
        and clean(table[1][0]).startswith("Scheme wise Value")
        and clean(table[2][0]) == "Total Units",
        "pension_holdings",
    )
    nav_day = re.fullmatch(r"NAV as on (\S+)", clean(table[3][0]))
    require(nav_day, "pension_nav_date")
    nav_date = printed_date(nav_day[1], "%d-%b-%y")
    # A period can end on a weekend or holiday, which has no NAV of its own.
    require(end - _NAV_AGE <= nav_date <= end, "pension_nav_date")
    result = []
    schemes = _schemes(table[0][2:], tier)
    for column, (scheme, name) in enumerate(schemes, 2):
        cells = tuple(row[column] for row in table[1:])
        value, units, nav = map(number, cells)
        require(value >= 0 and units >= 0 and nav > 0, "pension_holdings")
        entry = PensionEntry(
            kind="holding",
            frequency=frequency,
            tier=tier,
            scheme=scheme,
            scheme_name=name,
            as_of=end,
            amount=value,
            nav=nav,
            units=units,
            raw_cells=cells,
        )
        check_priced(entry)
        result.append(entry)
    return schemes, result, nav_date


def _receipts(table, tier, start, end, frequency):
    """Return the contributions. An empty period prints one fixed row."""
    require(
        [[clean(c) for c in row] for row in table[:2]] == _CONTRIBUTION_HEAD,
        "pension_contribution_head",
    )
    rows = table[2:]
    if [[clean(c) for c in row] for row in rows] == [[_NO_CHANGE] + [""] * 5]:
        return []
    require(rows, "pension_contributions")
    result = []
    for row in rows:
        day = printed_date(clean(row[0]), "%d-%b-%y")
        text = clean(row[1])
        employee, employer, total = map(number, row[3:])
        require(
            _RECEIPT.fullmatch(text)
            and start <= day <= end
            and min(employee, employer) >= 0
            and total > 0,
            "pension_contribution",
        )
        result.append(
            PensionEntry(
                kind="receipt",
                frequency=frequency,
                tier=tier,
                as_of=day,
                description=text,
                employee_amount=employee,
                employer_amount=employer,
                amount=total,
                raw_cells=tuple(row),
            )
        )
    return result


def _balance(row, label, day, first, count):
    """Read an opening or closing row, which prints only units."""
    amounts, units = row[first::2], row[first + 1 :: 2]
    require(
        clean(row[1]).lower() == label
        and printed_date(clean(row[0]), "%d-%b-%y") == day
        and not any(map(clean, [*row[2:first], *amounts]))
        and len(units) == count,
        "pension_balance",
    )
    values = [number(cell) for cell in units]
    require(min(values) >= 0, "pension_balance")
    return values


def _transactions(table, schemes, tier, start, end, frequency):
    """Read each movement from its two rows. The second one holds the NAV."""
    head = [clean(cell) for cell in table[0]]
    first = 3 if head[2] == _CHARGE_COLUMN else 2
    width = first + 2 * len(schemes)
    blank = [""] * first
    pairs = len(schemes)
    require(
        len(table) >= 5
        and all(len(row) == width for row in table)
        and _schemes(table[0][first::2], tier) == schemes
        and not any(head[first + 1 :: 2])
        and [clean(c) for c in table[1]]
        == blank + ["Amount (Rs)", "Units"] * pairs
        and [clean(c) for c in table[2]] == blank + ["NAV (Rs)", ""] * pairs,
        "pension_transaction_head",
    )
    opening = _balance(table[3], "opening balance", start, first, pairs)
    closing = _balance(table[-1], "closing balance", end, first, pairs)
    rows = table[4:-1]
    require(len(rows) % 2 == 0, "pension_movement")
    groups = []
    previous = start
    for main, below in zip(rows[::2], rows[1::2], strict=True):
        text = clean(main[1])
        day = printed_date(clean(main[0]), "%d-%b-%y")
        charge = _CHARGE.fullmatch(text) is not None
        require(
            (charge or _ALLOTMENT.fullmatch(text))
            and previous <= day <= end
            and not any(map(clean, below[:first] + below[first + 1 :: 2])),
            "pension_movement",
        )
        previous = day
        group = []
        for index, (scheme, name) in enumerate(schemes):
            at = first + 2 * index
            cells = (main[at], main[at + 1], below[at])
            amount, units, nav = map(number, cells)
            require(
                nav > 0
                and (max(amount, units) <= 0 if charge else True)
                and (min(amount, units) >= 0 if not charge else True),
                "pension_direction",
            )
            entry = PensionEntry(
                kind="charge" if charge else "allotment",
                frequency=frequency,
                tier=tier,
                scheme=scheme,
                scheme_name=name,
                as_of=day,
                description=text,
                amount=amount,
                nav=nav,
                units=units,
                raw_cells=(main[0], main[1], *cells),
            )
            check_priced(entry)
            group.append(entry)
        printed = clean(main[2]) if first == 3 else ""
        require(bool(printed) == charge, "pension_charge")
        if charge:
            check_sum([entry.amount for entry in group], number(printed))
        groups.append(tuple(group))
    letters = [letter for letter, _ in schemes]
    return (
        dict(zip(letters, opening, strict=True)),
        groups,
        dict(zip(letters, closing, strict=True)),
    )


def _summary(table, end):
    """Read the totals of the tier, which cover its whole life."""
    head, values = [clean(c) for c in table[0]], table[-1]
    require(
        len(table) in (2, 3)
        and not any(clean(c) for row in table[1:-1] for c in row)
        and len(head) in (7, 8)
        and head[-2] == "Return on Investment (XIRR)"
        and re.fullmatch(r"-?[0-9]+\.[0-9]{2}%", head[-1])
        and not any(map(clean, values[-2:])),
        "pension_summary",
    )
    result = {"return": head[-1]}
    for title, cell in zip(head[:-2], values[:-2], strict=True):
        names = [
            name for text, name in _SUMMARY.items() if title.startswith(text)
        ]
        require(len(names) == 1 and names[0] not in result, "pension_summary")
        days = re.findall(_DAY, title)
        require(
            all(
                printed_date(day.replace(", ", ","), "%b %d,%Y") == end
                for day in days
            ),
            "pension_summary_date",
        )
        result[names[0]] = number(cell)
    require(
        set(_SUMMARY.values()) - {"charges"} <= result.keys(),
        "pension_summary",
    )
    return result


def _preference(table):
    require(
        len(table) > 2
        and all(len(row) == 3 for row in table)
        and [clean(c) for c in table[1]]
        == ["Investment Option", "Scheme Details", "Percentage"],
        "pension_preference",
    )
    return [[clean(cell) for cell in row[1:]] for row in table[2:]]


def _changes(section, start, end):
    """Keep requests such as a new scheme choice. They move no units."""
    table = section["tables"].get("changes")
    part = (
        clean(section["text"])
        .partition("Changes made during the selected period")[2]
        .partition("Contribution/Redemption Details")
    )
    require(part[1], "pension_changes")
    if table is None:
        require(clean(part[0]) == _NO_CHANGE, "pension_changes")
        return []
    require(len(table) > 1, "pension_changes")
    for row in table[1:]:
        day = printed_date(clean(row[0]), "%d-%b-%y")
        require(
            start <= day <= end and all(map(clean, row)), "pension_changes"
        )
    return [[clean(cell) for cell in row] for row in table[1:]]


def _read_tier(section, start, end, frequency):
    tables, tier = section["tables"], section["tier"]
    require(
        {
            "preference",
            "summary",
            "holdings",
            "contributions",
            "transactions",
        }
        <= tables.keys(),
        "pension_missing_table",
    )
    schemes, holdings, nav_date = _holdings(
        tables["holdings"], tier, end, frequency
    )
    receipts = _receipts(tables["contributions"], tier, start, end, frequency)
    opening, groups, closing = _transactions(
        tables["transactions"], schemes, tier, start, end, frequency
    )
    movements = [entry for group in groups for entry in group]
    check_units(opening, movements, closing, holdings)
    check_receipts(
        receipts, [group for group in groups if group[0].kind == "allotment"]
    )
    summary = _summary(tables["summary"], end)
    check_totals(
        summary["value"],
        summary["contributed"],
        summary["withdrawn"],
        summary["gain"],
        holdings,
    )
    details = {
        "tier": tier,
        "nav_date": nav_date.isoformat(),
        "summary": {name: str(value) for name, value in summary.items()},
        "opening_units": {k: str(v) for k, v in opening.items()},
        "preference": _preference(tables["preference"]),
        "changes": _changes(section, start, end),
    }
    return [*receipts, *movements, *holdings], details


class NpsStatementReader:
    reader_key = "nps_statement"

    def can_read(self, context):
        pages = context.pdf_document.pdf.pages
        text = clean(pages[0].extract_text()) if pages else ""
        return (
            "NPS TRANSACTION STATEMENT" in text
            and "NPS Transaction Statement for Tier" in text
        )

    def read(self, context):
        require(self.can_read(context), "pension_layout")
        sections = _sections(context.pdf_document.pdf.pages)
        account, active = _identity(sections[0])
        printed = sections[0]["period"]
        require(
            all(
                _identity(s) == (account, active) and s["period"] == printed
                for s in sections
            )
            and [s["tier"] for s in sections] == sorted(active),
            "pension_sections",
        )
        start, end, frequency = _period(printed)
        entries, tiers = [], []
        with localcontext() as ctx:
            ctx.prec = 64
            for section in sections:
                rows, details = _read_tier(section, start, end, frequency)
                entries += rows
                tiers.append(details)
        # The time of generation is left out, so a copy sent again matches.
        period = [start.isoformat(), end.isoformat()]
        return StatementResult(
            self.reader_key,
            "Protean",
            "pension_statement",
            context.statement_input.source_uri,
            account,
            [],
            {
                "statement_period": period,
                "frequency": frequency,
                "account_group": document_key(
                    self.reader_key, account, "account"
                ),
                "tiers": tiers,
            },
            document_key=document_key(
                self.reader_key, account, *period, frequency
            ),
            pensions=tuple(entries),
        )
