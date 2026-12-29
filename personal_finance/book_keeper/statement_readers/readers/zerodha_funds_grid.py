"""Rebuild the 17-column ledger tables that Zerodha used until June 2026.

Two printing faults make ordinary table extraction unsafe here, and neither
raises an error:

* A long amount runs over its cell border. Its last digit is then read as part
  of the next column.
* A row that starts a new page has its top border on the page before. It is
  then left out of the table. A heading row can even be cut in two.

So each piece of text belongs to the column in which it starts, and every
printed account number must end up in a row.
"""

import re

from book_keeper.statement_readers.readers.investment_pdf import require

_HEADER = (
    "uniqueclientcode(ucc)",
    "chargesdate",
    "backofficeclientcode",
    "clientname",
    "clientpan",
    "transactiondate",
    "settlementdate",
    "clearingcorporation/clearingmember",
    "segmenttype",
    "settlementno",
    "bill/chqno",
    "transactiontype",
    "particulars/narration",
    "voucherno",
    "debit(rs.)",
    "credit(rs.)",
    "balance(rs.)",
)
_CLEAR = "statement of account reflecting clear balance"
_PENDING = "pending obligations/uncleared cheques"
_BLANK = {"", "NA"}
# Dates, settlement, bill and voucher numbers, and the three amounts.
_UNBROKEN = (0, 1, 4, 5, 8, 9, 10, 11)


def _starts_text(char, previous):
    """Tell whether a character begins a new piece of text."""
    if previous is None or abs(char["top"] - previous["top"]) > 1:
        return True
    gap = char["x0"] - previous["x1"]
    # Letters may be drawn closer together or further apart. The characters of
    # a number never are, so any other step is a number in the next column.
    if re.fullmatch(r"[0-9.-]+", previous["text"] + char["text"]):
        return abs(gap) > 0.2
    return not -1.5 <= gap <= 0.5


def _row(chars, lefts, top, bottom):
    columns = [[] for _ in lefts]
    previous = None
    for char in chars:
        middle = (char["top"] + char["bottom"]) / 2
        if not top <= middle < bottom:
            continue
        starts = _starts_text(char, previous)
        previous = char
        if starts:
            column = sum(left <= char["x0"] for left in lefts) - 1
            require(column >= 0, "funds_column")
            columns[column].append("")
        columns[column][-1] += char["text"]
    return [" ".join(" ".join(runs).split()) for runs in columns]


def _is_header(row):
    # A full stop moves between two of the headings, so ignore it at the end.
    return tuple("".join(c.lower().split()).rstrip(".") for c in row) == tuple(
        c.rstrip(".") for c in _HEADER
    )


def _belongs(row, account):
    """Check the identity cells of a row and return the other twelve.

    The name and tax number are left out, so they are never stored.
    """
    if row[0] == account:
        charged = "".join(row[1].split())
        require(
            row[2] == account
            and row[3]
            and row[4]
            and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", charged),
            "funds_row_identity",
        )
    else:
        require(
            all(cell in _BLANK for cell in row[:16]) and row[14] == "NA",
            "funds_row_identity",
        )
        return ["NA"] * 11 + [row[16]]
    values = row[5:]
    # Narrow columns wrap dates and reference numbers.
    for index in _UNBROKEN:
        values[index] = "".join(values[index].split())
    if values[1] == "None":
        values[1] = ""
    return values


def _same_columns(first, second):
    return len(first) == len(second) and all(
        abs(a - b) <= 2 for a, b in zip(first, second)
    )


def _tables(page):
    result = []
    for table in page.find_tables():
        rows = [row.cells for row in table.rows]
        require(
            all(len(r) == len(_HEADER) and all(r) for r in rows), "funds_grid"
        )
        lefts = [cell[0] for cell in rows[0]]
        require(
            all(_same_columns([cell[0] for cell in r], lefts) for r in rows),
            "funds_grid",
        )
        result.append(
            (table.bbox[1], lefts, [(r[0][1], r[0][3]) for r in rows])
        )
    return result


def _lines(page):
    return [
        (line["top"], line["bottom"], " ".join(line["text"].split()))
        for line in page.extract_text_lines(x_tolerance=1, y_tolerance=3)
    ]


def read_tables(pages, account):
    """Return the cash rows and the pending rows, each with twelve cells."""
    sections, current, lefts = [], None, None
    printed, heading = 0, None
    for index, page in enumerate(pages):
        lines = _lines(page)
        printed += sum(text.split(" ")[0] == account for *_, text in lines)
        events = [
            (top, bottom, text.lower().startswith(_PENDING), None)
            for top, bottom, text in lines
            if text.lower().startswith((_CLEAR, _PENDING))
        ] + [(top, None, None, table) for top, *table in _tables(page)]
        events.sort(key=lambda event: event[0])
        first = events[0][0] if events else page.height
        above = [text for top, _, text in lines if top < first]
        if heading is not None:
            # The page break cut the heading row of a table in two.
            # Both halves use the columns of the table that goes on below.
            # If nothing was printed before the break, the table below has the
            # whole heading, and it is checked there like any other.
            require(events and events[0][3] is not None, "funds_columns")
            lefts = events[0][3][0]
            rest = _row(page.chars, lefts, float("-inf"), first)
            start = _row(heading[0], lefts, heading[1], float("inf"))
            if any(start) or any(rest):
                joined = [f"{a} {b}" for a, b in zip(start, rest)]
                require(_is_header(joined), "funds_columns")
                current = sections[-1]
            heading = None
        elif index and any(t.split(" ")[0] == account for t in above):
            require(current is not None, "funds_page_break")
            row = _row(page.chars, lefts, float("-inf"), first)
            current.append(_belongs(row, account))
        for _, bottom, pending, table in events:
            if table is None:
                require(len(sections) == int(pending), "funds_sections")
                current, below = None, bottom
                sections.append([])
                continue
            columns, bands = table
            rows = [_row(page.chars, columns, *band) for band in bands]
            if current is None:
                require(sections and _is_header(rows[0]), "funds_columns")
                current, lefts = sections[-1], columns
                rows = rows[1:]
            else:
                # Only a table cut by a page break goes on without a heading.
                require(
                    table is events[0][3]
                    and index
                    and _same_columns(columns, lefts),
                    "funds_tables",
                )
            current += [_belongs(row, account) for row in rows]
        if sections and current is None:
            heading = page.chars, below
    require(len(sections) == 2 and all(sections), "funds_missing_rows")
    require(
        printed == sum(r[0] != "NA" for rows in sections for r in rows),
        "funds_unread_row",
    )
    return sections
