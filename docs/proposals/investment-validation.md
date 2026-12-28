# Phase 2B validation report

**Local implementation, producers disabled.** All four families have a reader
and a tested path into PostgreSQL.
No database change, email export, deployment, replay or backfill has run
in the cloud.

## Results

| Check | Result |
|---|---|
| Python 3.14 offline regression | @@FULL@@ tests and 145 subtests passed. Seven opt-in private statement checks skipped. |
| PostgreSQL 16.16 | 21 integration tests passed using the real writer, migrations 0001 through 0018, and a temporary database. |
| Real samples, in memory | 29 older weekly ledgers from March 2024 to June 2026, the current ledger layout, 54 of about 130 contract notes from 2024, all seven contract notes received in 2026, all 34 CAS files from March 2024 to October 2026 and four Coin emails passed every check. |
| CAS parser on the samples | 13 to 15 pages in 3.4 to 4.2 seconds, with a peak of 139 MiB. The largest annual statement took 9.3 seconds. The Lambda has 512 MB and 120 seconds, but a slower CPU. |
| Synthetic PDF workload | 43 pages and 1,548 rows, 12.99 seconds elapsed, 12.73 CPU seconds, 50.24 MiB peak process working set. |
| Deployment | Unverified. No live queue, bucket, DynamoDB, Aurora or Lambda calls. |

The regression suite used the isolated source tree. Ignored local Gmail CLI
helpers were absent, so the repository omitted their test module. Migration
safety and the existing notification tests ran. A separate Python 3.13
syntax check for BookKeeper also passed, although the deployment templates
specify Python 3.14.

The Windows integration run used a temporary password-protected server on
loopback and selected the writer role for application queries. The cluster
stopped after the tests. The Linux test entry point starts a cluster with
a private Unix socket. The GitHub Actions job has not been run. The local
adapter translates Data API parameters into PostgreSQL bindings. It cannot
reproduce network timeouts or AWS permissions.

## Observed synthetic outcomes

| Scenario | Outcome |
|---|---|
| Same ledger delivered concurrently | One completed original and one duplicate |
| Different contents arrive concurrently for one key | One original and one conflict for review |
| Two equal rows in a document | Both positions retained |
| Claim expired before save | No new source rows |
| Invalid entry in batch two | Entire write rolled back, including the first 100 rows |
| Reprocessed email with changed NAV | Conflict for review |
| Contract note with only a quantity or only a charge changed | Conflict for review |
| CAS with only one unit balance changed | Conflict for review |
| Same note or CAS under another name | Linked as a duplicate, no new rows |
| Same note delivered twice at once | One original and one duplicate |
| Failure after the trades, or in the last of three asset batches | No rows left. A retry then succeeded. |
| Rows added after the claim expired or the statement completed | Refused by the database |
| Recovery of a statement with trade, charge or asset rows | Refused |
| Five ledger weeks with one balance error, a missing week and a rounded balance | FIRST, MATCHED, BALANCE_BREAK, GAP, ROUNDING_DIFFERENCE |
| Trades with both or neither of ISIN and contract, or a settlement date on a derivative | Refused by the database |
| Synthetic redemption HTML through the JSON reader and PostgreSQL | One order, no inferred transaction date, no bank posting or duplicate on replay |

## What can run

### 2B.2 Funds Ledger

Seven one-page weekly samples were checked in memory through the default
reader registry, the fingerprint function and source row serialization.
All seven passed, including four explicit no-activity weeks. The other
three yielded nine posted movements and two pending rows in total.
No private PDF is used in the automated suite. Its synthetic tests include
real PDF bytes, extraction from renamed files and a separate writer test.

| Printed evidence | Stored field | Type | Required | Check | Confidence |
|---|---|---|---|---|---|
| UCC | account identifier, document key input | text | yes | unique header | high |
| From and to dates | statement period | dates | yes | repeated title and pending date | high |
| Transaction date | transaction_date | date | yes | within period | high |
| Settlement date and number | reported_fields | date text and text | optional | date syntax if present | high |
| Clearing member, segment, bill, type, voucher | reported_fields | text | yes | complete cells | medium |
| Narration | description and reported_fields | text | yes | nonempty | high |
| Debit and credit | amount and direction | numeric and text | yes | exactly one positive | high |
| Running balance | running_balance | numeric | clear rows | previous balance minus debit plus credit | high |
| Pending obligations | pending_rows | ordered JSON array | section required | separate balance marker, no cash posting | high |
| No activity marker | validated_empty and closing_balance | boolean and decimal text | empty weeks | full marker row | high |

The first row has no independent opening to check. The end balance is the
last running balance or the amount on the no-activity row. No separate
totals are printed. Opening, independent closing and totals checks remain
NOT_CHECKED. A missing last row or a change to the first amount alone can
escape within-document checks. Use the read-only continuity query for
adjacent weeks. In PostgreSQL a change only to the pending table produced a
conflict. A replay under another filename added no cash rows.

**The 17-column layout.** 29 of about 115 weeks from before late June 2026 were read, with
326 movements. All pass. They include weeks with several segments and up to 25 movements
on two pages. The samples were chosen over the whole range. Ten neighbouring pairs of weeks
could be compared: six agree within half a paisa and four differ by one paisa, because
Zerodha rounds the balance again in each week. The continuity query reports such a
difference as `ROUNDING_DIFFERENCE`.

The pending rows of this layout print a balance that adds up from zero, which is
checked. In the current layout, multiple pages are still rejected. Unknown headings and
additional tables are rejected in both. `PDF_RULES` assigns the
rules to the two PDF labels.

Unknown PDFs under an opted-in label go to the `unsupported/` folder inside that
label's own prefix, so the label needs one settings entry. No password is stored in
source. The normal exporter unlocks the files first. BookKeeper receives their events and
acknowledges them without opening the files.
An unreadable PDF receives a failed outcome and later attachments continue.
Transport failures remain retryable. No live permissions have been granted.

### 2B.3 Contract Note

Seven notes from 2026 were read. Four net amounts match their parts, and three differ by
exactly 0.01, because every amount in the charge table is printed to two decimals. The
reader accepts exactly 0.01, or at most 0.0001, and records it as `ROUNDING_DIFFERENCE`.
It rejects any other difference.

| Printed evidence | Stored field | Type | Required | Check | Confidence |
|---|---|---|---|---|---|
| UCC and note number | document key input | text | yes | unique, and equal to the invoice reference | high |
| Trade and settlement dates | trade_date, settlement_date | date | yes | settlement is not earlier | high |
| Annexure A execution | trade row | text and numeric | yes | quantity times rate equals value | high |
| Buy or sell | side | text | yes | sign of the value | high |
| Security summary | checks only | | yes | quantity, average price and net value | high |
| Charges | charge row | numeric | printed ones | sum equals the net amount, or is off by 0.01 or at most 0.0001 | medium |

All seven have five pages, one equity segment and zero brokerage.

**Notes from 2024.** 54 of about 130 were read, with 547 trades and 361 charges. All pass,
and 19 are `ROUNDING_DIFFERENCE`. The reader was written with 18 of them. The other 36 were
tested later in two batches. One of those was rejected at first, because its summary prints
a sale with a minus sign, and that case was then added. The second batch of 20 passed
without a change. The files that were not read can still hold something new. They would be
rejected, not stored wrongly.

The note of 30 August 2024 was sent twice. Both copies hold the same rows, so the second
is a duplicate.

| Printed evidence in 2024 | Stored field | Type | Required | Check | Confidence |
|---|---|---|---|---|---|
| Contract description | contract | text | derivatives | listed in the summary or subtotal | high |
| Gross and net rate | rate | numeric | yes | equal, and quantity times rate equals value | high |
| Brokerage of a segment | charge row | numeric | printed ones | part of the net amount | medium |
| Subtotals until July, summary from August | checks only | | yes | quantity and value of every group | high |

### 2B.4 Coin

Three layouts are supported. Current allotment and redemption reports use two
columns under a heading that states the success. One redemption report from
September 2025 has seven columns and another sender. The success text is required,
because failed orders use the same table. Large amounts can be printed as
`1.5e+06`, which may have lost digits, so the metadata counts them. The exporter keeps blank cells, normalized
text and explicit line breaks. It omits surrounding HTML and email text.
The reader rejects additional columns, unexpected rows and malformed numbers.
There is no supported mixed-status layout. Reject such documents for review.
Order progress and news emails are excluded. Any other Coin subject fails.

| Report evidence | Stored field | Type | Required | Check | Confidence |
|---|---|---|---|---|---|
| Fund in either report | fund | text | yes | nonempty | high |
| Folio in an allotment detail | folio | text | value optional | empty stays null | medium |
| NAV and units | nav, units | numeric | yes | positive, exact decimal | high |
| Amount | amount | numeric | yes | printed currency format, nonnegative | high |
| Stamp duty | stamp_duty | numeric | allotments | nonnegative | high |
| Settlement type | settlement_type | text | seven-column redemptions | preserve printed text | medium |
| Exit load and STT | exit_load, stt | numeric | seven-column redemptions | nonnegative | high |
| Receipt time | received_at | timestamptz | yes | offset and receipt month | high |
| Transaction date | transaction_date | date | absent in these rows | null, never inferred | high |

Confidence is limited to the sampled structures. Additional sender domains,
other layouts and rejected orders are unverified. Printed amounts are not recomputed from rounded NAV. A new
message is distinct evidence even when it resembles an earlier message.
The next phase must decide how to relate different messages.

The isolated schema introduces Coin first because it is the first family
with enough evidence for a typed investment row. Keep 0014 and 0015 in
separate reviews. Later trade work needs a new migration. Never edit an
applied file. Enable the consumer before any producer. `COIN_LABELS`
names the Coin label. Do not scan it before both Lambdas are deployed.
Its configured S3 parent must be the watched statements root so the exporter
can append the investments folder and local receipt month.

The [replay tool](../../tools/replay_coin.py) previews one connection, label,
family and inclusive local date range. It expects REPLAY_TABLE,
REPLAY_CONNECTION and REPLAY_LABEL. Applying also requires REPLAY_QUEUE,
the enabled route and explicit live authorization. The default is read-only
and still needs AWS approval. Conditional writes protect completed rows,
reserved exports and changed registrations. An interrupted send leaves
REPLAY_PENDING, which a repeat of the same scope can dispatch. No label
checkpoints are changed.

### 2B.5 CDSL CAS

All 34 files from March 2024 to October 2026 pass. CDSL issued April 2024 and
September 2024 twice. The April copies hold the same rows, so the second is a
duplicate. The September copies list the same movements in another order, so the
second is a conflict for review.

**A March statement covers the whole financial year.** It repeats the movements of the
other months. Never add movements across statements without removing that overlap.

| Printed evidence | Stored field | Type | Required | Check | Confidence |
|---|---|---|---|---|---|
| CAS ID and period | document key input | text and dates | yes | period repeated in every section | medium |
| Account number | account | text | yes | listed once in the summary | high |
| Holding | units, price, valuation | numeric | units optional | units times price, sum, count | high |
| Movement | opening, credit or debit, closing, reason | numeric and text | yes | adds up, and ends at the holding | high |
| Pledge | the same fields as a movement | numeric and text | yes | known wording, and the balance does not change | high |
| Fund transaction | the same fields, with price and valuation | numeric and text | yes | runs from the opening to the closing balance, and ends at the fund holding | high |
| Movement date | as_of | date | yes | inside the period | high |
| Folio holding | account, units, price, valuation | text and numeric | yes | grand total and summary | high |
| Portfolio history, asset classes, account details | not stored, named in metadata | | | | |

Some bonds print a price of zero with a value. The value is kept and still counts towards
the account total, and the metadata counts such rows. Joint holders have not been seen.
The reader refuses headings that it does not know.

The workload benchmark measures extraction of generated seven-column tables,
including page cleanup. It excludes the CAS parser, measured above, and the
database.
The sample size is a comparison point, not a verified maximum statement size
or a Lambda sizing recommendation.

### 2B.6 Coverage and remaining evidence

The [continuity](../../personal_finance/data-auto-deploy/review/funds_continuity.sql)
and [coverage](../../personal_finance/data-auto-deploy/review/investment_coverage.sql)
queries ran in a read-only PostgreSQL transaction. They cover all
four families, outcomes, missing CAS months, interior missing weeks, gaps between report months
and unchecked documents. They do not establish periods outside the observed
range. Archived and excluded attachments remain in DynamoDB, outside those
Aurora counts.

A day without a contract note may simply have no trades, so a missing note
cannot be detected. Phase 3 still lacks complete cash coverage, corroborated
order dates and relationships between sources. Real-file validation, a bounded pilot and replay evidence
remain necessary. No accounting matches or investment returns are inferred.
