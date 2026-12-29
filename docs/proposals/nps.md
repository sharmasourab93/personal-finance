# NPS statements

**Live on `dev`, except for the layout of November 2026, which still needs a BookKeeper
deployment.** This page describes how to read the National
Pension System (NPS) transaction statements that Protean sends by email. See
[all proposals](README.md) and the [next sources](next-sources.md).

## Scope

Read only the statement PDFs under the Gmail label `IT/Retirals/NPS`. The same label holds
contribution alerts, which have no PDF. They are left out.

The reader accepts all 25 statements that were emailed: two annual and 23 monthly. They
cover April 2023 to February 2026, and November 2026. They were also saved to a local
database, where a second copy of each was marked as a duplicate.

## What a statement contains

A statement covers a month or a financial year. It repeats these parts for Tier I and,
if it is active, Tier II:

| Part | Fields |
|---|---|
| Header | Period, account number, status of each tier |
| Investment summary | Value, number of contributions, total contributed, total withdrawn, gain, return |
| Scheme summary | Value, units and NAV of each scheme on the last day |
| Contributions | Date, description, uploaded by, employee share, employer share, total |
| Transactions | Opening units, each movement with its amount, NAV and units per scheme, closing units |

The header also prints a name, address, phone number, email address and nominee. Never store
or log them. Notes and fee tables fill the other pages and are not read.

**Known differences between statements:**

- The number of schemes changes. The reader takes the columns from the heading.
- A column for charges appears only in some statements.
- The fund manager's printed name changed. Use the tier and the scheme letter (E, C, G or A)
  to follow a scheme over time, and keep the printed name.
- A long transaction table continues on the next page without a heading.
- A statement can list scheme changes made by the subscriber. They move no units, so they
  are kept in the metadata.
- If a period ends on a weekend or holiday, the NAV is from an earlier day. The reader
  accepts up to seven days and keeps the date in the metadata.

**The layout of November 2026** prints the same facts in another form:

- Each scheme has its own transaction table, and the scheme summary has one row per scheme.
- Scheme names end with `POP` or `DIRECT`. The name is stored as printed.
- There is no NAV date, so it is empty in the metadata.
- Each section prints only the status of its own tier. The reader cannot notice a missing
  Tier II section, as it does in the older layout.
- The transaction tables have no total for a charge. The reader compares the charges with the
  investment summary. No sample with a charge exists yet.

## Checks

All of these held in the 25 statements. The reader refuses a statement if one fails.

| Check | Allowed difference |
|---|---|
| Opening units plus movements equal closing units, for each scheme | None |
| Closing units equal the units in the scheme summary | None |
| Employee share plus employer share equals the contribution | None |
| A contribution equals the sum of its scheme amounts | None |
| A charge equals the sum of its scheme amounts, if the total is printed | None |
| All charges of a period equal the charges in the investment summary | None |
| Each contribution has units on the same date, for the same amount | None |
| Scheme values add up to the value of the tier | None |
| Gain equals value minus contributions plus withdrawals | None |
| Amount equals units times NAV | Rounding of one paisa |
| Scheme value equals units times NAV | Rounding of one paisa |

Contributions, voluntary contributions and quarterly charges are known movements. No sample
contains a withdrawal, a switch or a correction. The reader refuses them until a real one
is reviewed. It also refuses a period that is not a calendar month or a financial year.

The closing units of each month also equal the opening units of the next. The reader sees one
file at a time, so the [review queries](../../personal_finance/data-auto-deploy/review/pension_coverage.sql)
check this after loading. They also compare the monthly rows with the annual ones, and list
missing months.

## Storage

Migration `0019` adds `source.pension_source_tracker`. The current asset table does not fit,
because it needs an ISIN.

| Column | Notes |
|---|---|
| `statement_uuid`, `source_row_locator` | Primary key, as in the other source tables |
| `kind` | `receipt`, `allotment`, `charge` or `holding` |
| `frequency` | `monthly` or `annual`, the type of statement that printed the row |
| `tier` | 1 or 2 |
| `scheme`, `scheme_name` | Letter and printed name. Empty for a receipt. |
| `as_of` | Date of the movement or holding |
| `description` | Printed text, such as the month of the contribution |
| `employee_amount`, `employer_amount` | Receipts only |
| `amount`, `nav`, `units` | A charge is negative. A receipt has no NAV or units. |
| `raw_cells` | The printed cells, as in the other source tables |

- A `receipt` is one contribution. Its `allotment` rows show how it was split. Never add
  the two together.
- The table uses exact `numeric` values, the existing claim guard and the existing writer
  permissions. The constraints check which fields each kind needs.
- Totals, opening units, the period and whether the statement is annual go to the statement
  metadata.
- The time when the statement was generated is left out, so a copy sent again is a duplicate.

## Identity and overlap

The monthly and annual statements for March have the same filename. The document key is made
from the account number, the period and the type, never from the filename.

An annual statement repeats the rows of its months exactly. Both are stored in full,
and `frequency` tells them apart. The annual statement confirms the monthly ones: a review
query lists every row that only one of them printed.

The view `source.v_pension_movements` counts each movement once. It uses the monthly rows,
and the annual rows only for months of a tier without a monthly statement.

## Gaps

- No statement was found for December 2025, January 2026, or March to October 2026. The annual statement for 2025-26 is also missing.
- The first annual statement starts with units from earlier years. Older annual statements
  are needed for their dates and cost.

Both need files from the Protean portal, so the
[private upload](next-sources.md#private-upload) should follow this source. An annual
statement for each missing year is enough, plus monthly ones for the current year.

## Go live

The flow is the existing one. The Email Reader unlocks each PDF and stores it in S3. The S3
event starts BookKeeper, which writes the rows. The permissions and the event already cover
`statements/investments/`, so no new bucket or trigger is needed.

1. Run migration `0019`.
2. Deploy BookKeeper, then the Email Reader.
3. Check that the statement passwords and the label are in place. Both use the name
   `IT/Retirals/NPS`. This was done on 29 December 2026.
4. Run discovery for the label.
5. Run the review queries. Expect 2 annual and 23 monthly statements. The missing months
   are December 2025, January 2026, and March to October 2026. The last two queries should return no rows.
