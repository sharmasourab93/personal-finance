# Investments

**Phase 2B is implemented locally and awaits review. No investment routes are enabled.** See
[all proposals](README.md). Live access, deployment and backfills require
separate approval.

## Goal

Store what Zerodha, Coin and CDSL reported, exactly and once, so that the ledger
can be built from it later.

| Order | Family | Format | What it proves |
|---|---|---|---|
| 1 | Zerodha weekly Funds Ledger | PDF | Cash in, out and held at the broker |
| 2 | Zerodha Combined Contract Note | PDF | Trades executed, and their charges |
| 3 | Coin allotment and redemption reports | Email body | Mutual fund orders and units |
| 4 | CDSL Consolidated Account Statement (CAS) | PDF | Units held, and units moved |

**Out of scope:** other providers, matching records across sources, the ledger,
cost basis, capital gains, valuation and dashboards.

## What is implemented

| Family | Reader | Stored in | Migration |
|---|---|---|---|
| Funds Ledger | `zerodha_broker_ledger` | `source_tracker` | 0014 |
| Coin reports | `coin_report_v1` | `investment_source_tracker` | 0015 |
| Contract Note | `zerodha_contract_note` | `trade_source_tracker`, `charge_source_tracker` | 0016, 0017 |
| CDSL CAS | `cdsl_cas` | `asset_source_tracker` | 0018 |

Nothing is deployed, and no label is enabled. The
[validation report](investment-validation.md) lists the checks for each family and
what is still unverified.

## Slices

Work on one slice at a time. Each numbered item is one pull request, with at most
one migration. A BookKeeper that can read a family goes live before the label that
supplies it is enabled.

| Slice | Delivers | Done when |
|---|---|---|
| **2B.1 Layout evidence** | A local tool that describes a document with its contents masked, and this plan | The maintainer has reviewed layouts for all four families, and each has a field table |
| **2B.2 Funds Ledger** | Reader, PostgreSQL tests, document identity migration, selection rules and archive, Email Reader access, continuity query | Every pilot document is accounted for, and a replay adds no rows |
| **2B.3 Contract Note** | Extend PostgreSQL tests for atomic saves, trade table, charge table, reader and writer | A corrected note is a conflict, and a failure halfway through leaves no rows |
| **2B.4 Coin** | BookKeeper support, table export, targeted replay | Blank cells keep their position, and version 3 alerts are unchanged |
| **2B.5 CDSL CAS** | Holdings and movements table, reader by section, Lambda memory | Opening units plus credits minus debits equals closing units wherever all are printed |
| **2B.6 Coverage** | Read-only queries for missing periods and unchecked documents | The evidence the ledger will lack is listed |

### Capture a layout

Run this locally from the repository root, once for each sample:

```shell
python tools/layout_capture.py funds_ledger path/to/statement.pdf
python tools/layout_capture.py coin path/to/saved_email.html
```

The families are `funds_ledger`, `contract_note`, `coin` and `cas`. For encrypted
PDFs, set `STATEMENT_PASSWORDS` to the Email Reader JSON. The result is saved in
the Git-ignored `tmp/layouts/` folder.

The tool masks letters as X and digits as 9, including free text, data cells
and repeated headers. It prints fixed labels only for a complete first row in
the [reviewed list](../../tools/layout_allowlist.txt). For HTML, that row must
use header cells. Empty cells, positions, punctuation and lengths remain
visible. A PDF table has no guaranteed distinction between a heading and data.
The initial list contains synthetic examples only.

**Review each result before sharing it.** Check every visible label and the
surrounding structure. Keep uncertain text masked. If a row needs labels,
review the entire ordered list of generic headings before adding it. Never
add a value, fund name or identifier. Share only reviewed layouts.

### Evidence needed before a reader

Capture two or three examples per family, including the oldest supported
layout. For each family, record gaps and complete this table from the
reviewed evidence. Leave unresolved fields open.

| Printed field | Stored field | Type | Required or optional | Check | Confidence |
|---|---|---|---|---|---|

The maintainer runs all real-file checks. Use synthetic fixtures for code
review. Stop if a layout, identity field or reconciliation rule is unclear.
A pilot and bounded backfill require separate approval.

## Decisions

| # | Decision | Reason |
|---|---|---|
| D1 | Funds Ledger rows go to `source.source_tracker` with `statement_type = 'broker_ledger'` | It is a cash account statement. Settlement number, segment and voucher stay in `raw_fields`. |
| D2 | Each table arrives with the first reader that needs it | A schema approved before its documents are seen will be wrong |
| D3 | PDFs keep `document_type = 'STATEMENT'`. Coin JSON gets `INVESTMENT_EMAIL` and the path `<prefix>/investments/YYYY/MMM/<message-key>.json` | The type is set when a document is claimed, before it is read. The path makes the type known by then. |
| D4 | Selection rules are Python in the Email Reader, keyed by label. They return `PROCESS`, `ARCHIVE` or `EXCLUDE` for each attachment. Labels without rules are unchanged. | Extraction otherwise sends every PDF in a message to BookKeeper |
| D5 | An unknown PDF under a label with rules is archived and logged with a fixed reason code | It is kept and visible, and does not appear as a failed statement |
| D6 | The archive is the `unsupported/` folder inside the label's `statements/investments/` prefix. BookKeeper acknowledges its files without opening them. To process one, copy it into the parent folder. | One S3 permission and one event route cover both |
| D7 | `bookkeeper_tracker` gains a nullable `document_key`, unique among completed rows. It is a hash of reader key and account, with the period or the contract note number. A CAS uses its CAS ID as the account. The same key with different content is a conflict. | Filenames do not identify a corrected document. Bank and card statements leave it null. |
| D8 | Investment fingerprints are versioned. They cover every stored field and the printed totals. | `transaction_hash` ignores quantity, price and ISIN |
| D9 | `StatementResult` gains optional collections for trades, charges and asset records, all written in the existing transaction | A document cannot be half saved |
| D10 | Trades come from Annexure A. Weighted average rows only check them. | Prevents double counting |
| D11 | Charges have their own table with a `scope`. Printed totals are kept as checks. A charge is never spread across trades. | Keeps charges out of trade sums |
| D12 | For Coin, the Email Reader exports the recognized table with blank cells. BookKeeper parses it. | A parser fix can be replayed from S3 |
| D13 | The backfill covers the complete history. After it, only new messages are processed. | The maintainer wants every available file |
| D14 | A contract note's net amount may differ from its parts by exactly 0.01, or by at most 0.0001. Any other difference is rejected. | Notes print two decimals, and many real notes are off by one paisa. The difference is recorded, not hidden. |

### Weekly Funds Ledger reader

The isolated implementation registers `zerodha_broker_ledger`. It requires a
matching account and period header, the clear balance section, the dated
pending section and both complete tables. Only clear movements are cash
postings. Pending rows remain ordered in statement metadata and participate
in the investment fingerprint. A change there requires review.

In this layout the last running balance supplies the end balance. There is
no separate opening or independent closing summary. Validate each movement
after the first against the preceding running balance. The continuity
query can check the first movement against the previous week's close, or
compare the two printed balances directly for an explicit empty week. A
gap or an unavailable comparison never establishes a successful check.

**The older layout.** Until late June 2026 the ledger had 17 columns and could run over
two pages. Its PDFs have two faults that ordinary table extraction does not report:

- A long amount runs over its cell border, so its last digit lands in the next column.
- A row that starts a new page is left out of the table. The page break can also cut a
  heading row in two.

The reader therefore places each piece of text in the column where it starts, and rejects
the file unless every printed account number ends up in a row. Amounts have up to six
decimals and are stored as printed. Balances are rounded to two, so each one may differ
from its movement by at most half a paisa. The columns with the holder's name and tax
number are checked but never stored. There is one running balance, also in weeks with
several segments.

### Funds Ledger rollout checks

Before the Funds Ledger pilot, check the following in order.

1. Confirm the pilot date range. Do not scan the investment labels before
   then.
2. Run PostgreSQL upgrade and rollback tests before approving the identity
   migration. The draft keeps the five-argument function for existing writers
   and uses a sixth argument for keyed documents. Only unkeyed statements
   retain the filename rule. Include empty weeks, metadata and every stored
   business field in the investment fingerprint. Leave legacy hashes intact.
3. In the pilot, verify that a rejected attachment leaves a recorded
   outcome and later attachments can proceed. Confirm that replay preserves
   completed exports and BookKeeper skips the archive folder.
4. Account for every pilot document, verify that replay adds no rows and
   report continuity gaps separately from validation failures. The current
   summary can check printed debit and credit totals for a broker ledger.
   Its net movement calculation only covers banks and cards.

### Contract Note reader

- One row in Annexure A is one trade. Equal rows are separate partial fills.
- Quantity, weighted average price, value and net obligation must agree with the
  summary for each security.
- A charge that is not printed is not stored. It is not a zero charge.
- The printed net amount must agree with its parts, apart from a difference of exactly
  0.01 or at most 0.0001 (D14). Both are reported as `ROUNDING_DIFFERENCE`.
- Three layouts are accepted: the current one, the one used until July 2024 and the one
  used from August 2024.
- The 2024 layouts can hold equity and derivatives. A derivative is stored with its
  `contract` name. It has no ISIN and no settlement date.
- In 2024 brokerage is one amount for each segment. It is stored as a charge, and
  `brokerage` stays `NULL` for each trade.
- Until July 2024 the subtotals check the trades. From August 2024 the summary does.
- A note from early August 2024 prints a sale with a minus sign in its summary. Only that
  case is accepted. The metadata counts it in `reversed_summary_signs`.
- In the current layout, derivatives and brokerage above zero are still rejected,
  because no such note has been seen.

### CDSL CAS reader

- The summary page lists every account with its number of securities and value.
  Every account section must agree with it, and so must the funds and the total.
- Each movement must add up, follow the previous one and end at the printed holding.
- A row without a security continues the row above it, and must add up as well.
- A pledge is stored as its own kind, because the units stay in the account. Only known
  wording with an unchanged balance is accepted.
- Fund transactions must run from the printed opening balance to the closing balance,
  and end at the fund holding.
- Footnote marks after an ISIN are removed. The printed cell keeps them.
- Some 2024 fund tables cut off the first letter of the ISIN. It is restored only from
  the complete ISIN printed above the scheme's transactions.
- Page numbers, periods and dates must agree across the document.
- An unknown table, heading or account rejects the document.
- A dash is stored as `NULL`. The printed value of such a holding is kept.
- Some NSDL rows print the year 2025 as 0025. The century is restored only if the
  date then falls inside the statement period. The original stays in `raw_cells`.
- The commission table is kept in the statement metadata. It is not a charge.
- The document key uses the CAS ID and the period.

**Known limit:** an account's earliest movement has no other printed figure to
check it. The same is true for a pledge. If its text were missing from the PDF, the reader
could not tell.

## Rollout

Each step needs separate approval.

1. Merge the migrations one at a time, in order. A merge to `dev` applies them.
2. Deploy BookKeeper, then the Email Reader. The labels are set
   in `PDF_RULES` and `COIN_LABELS`, so nothing may scan them before both are deployed.
3. Check the three label rows and their settings entries. All other PDFs under a label
   with rules are archived.
4. Scan one label for a short date range and account for every document.
5. Backfill the complete history. After that, process only new messages.
6. Delete the layout capture tool, its list and its tests.

## Financial rules

- Use `Decimal` and `numeric`. Keep every printed decimal place of units and NAV.
- A missing value is `NULL`. Never use zero, the received date or a date from the
  subject in its place.
- Save every recognized row, or reject the whole document with a fixed reason code.
- Equal rows are both real. A row is identified by its document and position.
- Keep the provider's wording for status and movement next to any normalized value.
- An allotment is not a SIP unless the source says so. A redemption report does not
  prove a bank credit.
- A holding is not a purchase, a security credit is not a buy, and market value is
  not cost.
- A security missing from a CAS does not mean a holding of zero.
- Report a check that could not run as not checked, never as passed.

## Open questions

| Slice | Question |
|---|---|
| 2B.3 | What does a derivative trade look like in the current contract note layout? |
| 2B.4 | Are Coin units held in demat form? Can the Coin table rows be stored in S3? |
| 2B.5 | How should the yearly overlap of the March statement be removed when movements are matched? |
