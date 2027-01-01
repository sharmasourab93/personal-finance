"""Invented provident fund passbooks in the printed layout. No real values.

The PostgreSQL checks also use this module, and they run without pytest.
"""

from datetime import date

MEMBER = "ABCDE" + "0" * 16 + "1"
OTHER = "ABCDE" + "0" * 9 + "X" + "0" * 6 + "2"
PERSON = "SYNTHETIC PERSON"
UNIVERSAL = "1002" * 3
PRIVATE = (MEMBER, OTHER, PERSON, "SAMPLE EMPLOYER", UNIVERSAL)
BLANK = [None] * 5


def rupees(value):
    """Print whole rupees with Indian commas."""
    digits = str(value)
    head, tail = digits[:-3], digits[-3:]
    while len(head) > 2:
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return f"{head},{tail}" if head else tail


def deposit(
    year, month, amounts=(1800, 550, 1250), wages=15000, old_style=False
):
    """A contribution for one wage month, credited on the next first."""
    credited = date(year + month // 12, month % 12 + 1, 1)
    due = (
        f"Cont. for the Due-Month\n{credited:%Y%m}"
        if old_style
        else f"Cont. for Due-Month {credited:%m%Y}"
    )
    return [
        f"{date(year, month, 1):%b-%Y}",
        f"{credited:%d-%m-%Y}",
        "CR",
        due,
        rupees(wages),
        rupees(wages),
        *map(rupees, amounts),
    ]


def transfer(
    wage, credited, amounts, text="TRANSFER IN - SAME OFFICE", member=OTHER
):
    """Money from an account at another employer."""
    text = f"{text}\n(Old Member Id-\n:{member}\n)"
    return [wage, credited, "CR", text, "0", "0", *map(rupees, amounts)]


def claim(wage, credited, amounts, text="Claim"):
    return [wage, credited, "DR", text, "0", "0", *map(rupees, amounts)]


def passbook(
    rows,
    *,
    year=2030,
    member=MEMBER,
    opening=(0, 0, 0),
    interest=(0, 0, 0),
    printed="05-12-2030 10:00:00",
):
    """Return the page of one year. The totals follow from the rows."""
    totals = {"CR": [0, 0, 0], "IN": [0, 0, 0], "DR": [0, 0, 0]}
    for row in rows:
        kind = "IN" if "TRANSFER" in row[3] else row[2]
        for column in range(3):
            totals[kind][column] += int(row[6 + column].replace(",", ""))
    closing = [
        opening[i]
        + totals["CR"][i]
        + totals["IN"][i]
        - totals["DR"][i]
        + interest[i]
        for i in range(3)
    ]

    def line(label, values):
        return [label, *BLANK, *map(rupees, values)]

    return [
        "lnL; / Member Passbook\n"
        "| Establishment ID/Name ABCDE0000000000 / SAMPLE EMPLOYER\n"
        f"| Member ID/Name {member} / {PERSON}\n"
        f"| UAN {UNIVERSAL}\n"
        f"/ EPF Passbook [ Financial Year - {year}-{year + 1} ]",
        [
            [
                "fooj.k / Particulars",
                *BLANK,
                "/\nEmployee\nBalance",
                "/\nEmployer\nBalance",
                "/\nPension\nBalance",
            ],
            line(f"OB Int. Updated upto 31/03/{year}", opening),
            [
                "/\nWage Month",
                "/ Transaction",
                None,
                "/ Particulars",
                "/ Wages",
                None,
                "/ Contribution",
                None,
                None,
            ],
            [
                None,
                "/ Date",
                "/ Type",
                None,
                "/ EPF",
                "/ EPS",
                "/\nEmployee",
                "/\nEmployer",
                "/\nPension",
            ],
            *rows,
            line(f"Total Contributions for the year [ {year} ]", totals["CR"]),
            line(
                f"Total Transfer-Ins/VDRs for the year [ {year} ]",
                totals["IN"],
            ),
            line(f"Total Withdrawals for the year [ {year} ]", totals["DR"]),
            line(f"Int. Updated upto 31/03/{year + 1}", interest),
            line(f"Closing Balance as on 31/03/{year + 1}", closing),
        ],
        f"Printed On : {printed}\n----- End Of Statement -----",
    ]


RUNNING = [deposit(2030, month) for month in range(3, 11)]
FULL = [
    *RUNNING,
    deposit(2030, 11),
    deposit(2030, 12),
    deposit(2031, 1),
    deposit(2031, 2),
]
