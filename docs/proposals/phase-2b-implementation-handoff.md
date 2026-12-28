# Phase 2B investment ingestion handoff

> **Completed on 28 December 2026.** The remaining steps in this handoff are done and
> merged into the working tree. This page is a record of the earlier state. For the
> current state, see the [proposal](investments.md) and the
> [validation report](investment-validation.md).

**28 December 2026 · Local review copy · Implementation paused**

The working copy is `tmp/codex-2b-review/` relative to the main repository.
Paths and links below refer to that copy unless otherwise stated. The work is
**not ready for deployment**. The latest offline suite has one failing test.
The CAS reader is unfinished and the latest database writes have not been
verified against PostgreSQL.

## Current position

| Slice | Implemented or observed | Gate still open |
|---|---|---|
| 2B.1 Layout evidence | Offline masked capture, synthetic privacy tests, proposal and model corrections. Later, the owner authorized targeted Gmail sample collection and local unlocking. | Confirm historical layouts and unsupported variants before backfill. |
| 2B.2 Funds Ledger | Registered reader, opt-in attachment selection, archive handling, identity, continuity query. Seven actual weeks read successfully. | Bounded live pilot, replay and coverage evidence. |
| 2B.3 Contract Note | Registered five-page equity reader, typed trades and charges, draft writer and schema. Three actual notes parsed. | Add synthetic reader coverage, verify the shared PDF change, exercise the new tables and review rounding. |
| 2B.4 Coin | Two table layouts, export, reader, order storage, bounded replay tool and synthetic integration tests. | Decide retention, handle unsupported layouts and verify an authorized pilot. |
| 2B.5 CDSL CAS | Three PDFs unlocked and inspected. Unit checks, typed asset record and draft table exist. | Implement and register the section reader, reconcile all sections and prove rollback and capacity. |
| 2B.6 Coverage | Read-only reports for ledger and Coin. | Extend reports to trades, charges, CAS, skipped checks and attachment outcomes. |

The [earlier validation report](investment-validation.md) and
[design proposal](investments.md) describe the checkpoint through the weekly
reader. Their statements that no contract reader or asset schema exists, or
that the encrypted PDFs could not be opened, are superseded by this handoff.

## Privacy and operating boundaries

- The original working tree was kept separate from the implementation. The
  main repository's ignored `financial_data/investment-pdfs-2b/` folder holds
  six encrypted originals, three contract notes and three CAS files. Both
  that folder and the isolated review path were checked against Git ignore rules.
- Gmail access was limited to obtaining the requested evidence. No mail was
  sent, relabeled or deleted. The seven weekly PDFs were already readable and
  were checked in memory. No decrypted PDF was intentionally written to disk.
- The Windows user environment variable `STATEMENT_PASSWORDS` supplied the
  credentials. The local helper accepts a JSON object mapping aliases to
  password strings. It tries configured passwords via the Email Reader. No
  S3 prefix is required for this local check. Do not paste credentials into
  a command, test, report or chat.
- No AWS calls, live schema changes, deployments, production replays,
  backfills, commits, pushes or merges were performed. No change was made to
  the user's parallel source checkout. The existing network block and the
  private-test opt-in remained in place.
- The isolated `tmp/` contains local probes, disposable test artifacts and
  snapshots. Keep it private. Do not publish the working directory as a ZIP.
  The review bundle described below is a deliberately limited selection.

## Verification record

| Check | Result | What it establishes |
|---|---|---|
| **Current offline pytest run** | **1 failed, 1,628 passed, 7 skipped, 145 subtests passed** in 57.93 seconds | Current isolated tree after the PDF and writer edits. All seven skips are opt-in private statement checks. |
| Earlier weekly-reader checkpoint | 1,629 passed, 7 skipped, 145 subtests passed | The last green full run preceded the contract reader and new writer changes. |
| PostgreSQL 16.16 | 11 passed against migrations 0001–0015 | Temporary local database, real writer, synthetic inputs. No test of 0016–0018 or the new insert path yet. |
| Patch reconstruction | Nine patches applied in order. 185 focused checks passed after including the baseline Git ignore file. | The earlier bundle reproduced the weekly-reader checkpoint. |
| Real-file checks | Seven weekly ledgers parsed. Six protected PDFs opened. Three contract notes parsed. | In-memory checks only. No private records were sent to a database. CAS work reached layout analysis. |
| Earlier synthetic PDF benchmark | 43 pages, 1,548 rows, 12.99 seconds elapsed, 12.73 CPU seconds, 50.24 MiB peak working set | Generic extraction on a local machine. CAS parsing, database time and Lambda capacity remain unmeasured. |

The failing test is
[`test_every_registered_reader_has_a_sample`](../../tests/book_keeper/test_reader_contract.py#L273).
The registry contains `zerodha_contract_note` and the test's `BUILDERS` map
does not. The shared fixtures assume cash movements. Add a typed investment
fixture and assertions for executions and charges while retaining the
registry-completeness check. A synthetic example alone will not prove that
the production writer is correct.

The earlier PostgreSQL run covered concurrent duplicate and conflict outcomes,
repeated rows, lost claims, rollback after a later batch failed, empty weeks,
continuity breaks and gaps, a pending-only correction, and Coin HTML through
order storage. Windows used a temporary password-protected server on loopback
and the application role. The Linux runner uses a private Unix socket.
Neither run established AWS permissions, Data API limits or Lambda timing.
The GitHub Actions job has not run.

## 2B.1 Capture and PDF unlocking

The [capture tool](../../tools/layout_capture.py) handles local PDF and HTML
inputs. It masks free text and data cells and permits complete reviewed header
rows from the [allowlist](../../tools/layout_allowlist.txt). Output goes to
ignored local storage. Synthetic tests cover identifying text, numeric data,
metadata, blank cells and failure output. Treat even masked layouts as private
until reviewed because geometry and token lengths remain visible.

All six encrypted samples accepted a configured password. The first failure
was `pdf_rewrite_failed` after successful decryption. Each PDF had a signature
widget whose value raised `PdfStreamError` when the strict PDF library copied
the page. A diagnostic isolated the failure to that value.

The draft [Email Reader fix](../../personal_finance/email_reader/file_processor/pdf_processor.py)
removes only the unreadable `/V` entry of a `/Widget` with field type `/Sig`
from the in-memory object before copying. It retains the annotation, its
appearance data and links. All six rewritten PDFs reopened. The original
encrypted file remains the signed source. The rewritten output cannot prove
signature validity. Visual equivalence, valid signature widgets and other
annotation types still need dedicated regression tests. This affects the
shared Email Reader and deserves independent review. BookKeeper continues to
reject encrypted input.

## 2B.2 Weekly Funds Ledger

The [weekly reader](../../personal_finance/book_keeper/statement_readers/readers/zerodha_funds.py)
recognizes a single-page statement by its contents. It checks the account,
repeated period, clear and pending headings, exact column order and both
tables. A printed no-activity marker is required for a quiet week. Unknown
rows, extra tables, malformed amounts and inconsistent balances reject the
document.

- Four of seven weeks had no activity. The other three yielded nine posted
  movements and two pending rows. The same movement can appear in both tables.
  Only the clear table posts cash. Ordered pending evidence stays in statement
  metadata and participates in the fingerprint.
- Cash rows use `source.source_tracker` and `broker_ledger`. The reader
  preserves source fields, including settlement, segment and voucher. The
  builder's bank default remains unchanged.
- No independent opening, closing summary or debit and credit totals appeared.
  The accumulator derives an internal starting point and removes it from
  reported metadata. The last printed balance is retained. Only transitions
  after the first row count as validated. Independent checks stay
  `NOT_CHECKED`.
- The [continuity query](../../personal_finance/data-auto-deploy/review/funds_continuity.sql)
  compares a prior close with the next opening when present, or checks the
  first movement or explicit empty-week balance. It reports overlaps, gaps
  and breaks separately. A missing last row or an altered first amount can
  escape checks within one document.

[Attachment rules](../../personal_finance/email_reader/core/attachment_selection.py)
operate at extraction. The proposed routing records a per-attachment outcome
and sends unknown PDFs under an opted-in label to the `unsupported/` folder
inside its prefix. BookKeeper acknowledges those files unopened. The normal
exporter unlocks archived PDFs, which needs a retention and access review.
`PDF_RULES` names the two PDF labels. Nothing is deployed yet.

## 2B.3 Zerodha Combined Contract Note

The [draft contract reader](../../personal_finance/book_keeper/statement_readers/readers/zerodha_contract.py)
is registered as `zerodha_contract_note`. Each of the three observed notes had
five pages. The registry and reader produced **four executions and 15 charge
components** in total. One note matched exactly and two returned
`ROUNDING_DIFFERENCE`. These counts preceded the latest persistence edits.

| Printed evidence | Treatment in the draft | Validation or limitation |
|---|---|---|
| Account, note and invoice references, dates, settlement | Account and note number identify the document. Dates and settlement evidence are retained. | Requires matching references and a settlement date on or after the trade date. |
| Annexure A equity rows | One `Trade` per position with identifiers, timestamps, side, exchange, quantity, rate, brokerage, signed value and source cells | Positive integral quantity, supported exchange, signed rate-times-quantity check. Only zero row-level brokerage was supported. |
| Weighted average rows | Statement metadata for validation | Compare grouped quantities, values, net quantities and obligations. Compare weighted averages at four decimal places. Never post the summary as additional trades. |
| Charge breakdown | One `Charge` for each printed component at segment scope | Preserve the source label and cells. Do not allocate charges across trades. Blank values stay absent. |
| Printed obligations and totals | Metadata, including the difference and check status | Compare signed executions with the pay-in or payout obligation and reconcile the components to the printed net. |

Two samples differed by one printed minor unit. The draft allows that bounded
difference, records it explicitly and rejects larger discrepancies. The
cause has not been established. The status name describes the working
interpretation. Confirm the tolerance before rollout. The older standalone
[check helpers](../../personal_finance/book_keeper/investments/checks.py) use
exact sums and do not implement this reader's tolerance.

Support is limited to the observed five-page equity layout. Older notes,
additional pages, active derivatives, differing per-fill brokerage, alternate
charges and other exchanges need separate evidence. The auxiliary tables
currently have shape checks. Strengthen their content checks before enabling
ingestion. No live contract-note producer was enabled.

## 2B.4 Coin

The [exporter](../../personal_finance/email_reader/file_processor/coin.py)
keeps the recognized table, blanks, line breaks and receipt metadata. It omits
the surrounding body. The [BookKeeper reader](../../personal_finance/book_keeper/investments/coin.py)
handles a two-cell allotment layout and a seven-cell redemption layout.
It retains printed units and NAV as exact decimals. Missing dates remain
absent, receipt time is separate, and redemption never creates a bank credit.
A blank folio does not shift later columns. Mixed statuses and unfamiliar
layouts still require review.

The synthetic end-to-end test exercised the investment email path and order
storage. The existing notification format remains separate. `COIN_LABELS`
names the Coin label. The [targeted replay tool](../../tools/replay_coin.py) is scoped to
a connection, label, family and date range. It protects completed records,
reserved exports and checkpoints. Even preview requires AWS access, so no
live command was run.

## 2B.5 CDSL Consolidated Account Statement

**No CAS reader is registered.** Three originals opened, with 13, 15 and
13 physical pages. The probes inspected structural patterns and arithmetic
without persisting decrypted PDFs. Findings below are candidates for the
reader and synthetic fixtures.

| Observation | Implementation implication |
|---|---|
| A cover page precedes the numbered statement. Each sample has a CAS identifier, period and account summary. | Check both physical and printed page counts. Cross-check the repeated period, account list and summary totals. Verify that the identity stays stable across corrections. |
| Text in different scripts overlaps. Some account identifiers and column headings contain duplicated glyphs. | A font-filtered view helped isolate the English text. Preserve the original source. Only collapse demonstrated duplicated glyph pairs when the result matches the printed summary uniquely. Reject ambiguity. |
| CDSL and NSDL accounts use distinct holding tables. Account headers, movements, holdings and portfolio totals can span pages. | Carry account and section state across pages. Associate rows by section and position. Reject a continuation without its account or a missing final total. |
| Movement rows have printed reasons, dates, opening units, credits, debits and closing units. The samples include a dash marker on the inactive side. | Preserve the movement reason and distinguish markers from missing values. Validate the unit equation where supported. Do not infer a buy, sale or cash payment. |
| Explicit no-transaction and nil-holding markers occur independently. Some holding balances use paired cells. | Do not manufacture zero positions or infer purchases. Keep separate balance categories and printed market values. |
| Mutual fund holdings occur in two table widths. Wrapped identifiers sometimes include discretionary hyphens. A separate commission disclosure appears in one sample. | Preserve folio, scheme, units, NAV, valuation and source cells. Normalize wrapped identifiers only after validation. Define how to retain commission disclosures or reject the unsupported section. |
| Account-level portfolio totals and mutual fund valuations agreed with the corresponding summary rows in the probes. | Reproduce these checks in the actual reader. The probes do not establish completeness or atomic storage. |

The existing [unit and section helpers](../../personal_finance/book_keeper/investments/assets.py)
return `NOT_CHECKED` for incomplete inputs and reject inconsistent complete
summaries. The draft asset table currently requires complete movement balances
and exactly one active side. Resolve marker semantics and incomplete rows
before connecting the reader. No actual CAS data has been written to a
database. No CAS performance or Lambda sizing claim can be made yet.

## Persistence, replay and draft migrations

| Migration | Purpose and status |
|---|---|
| [0014](../../personal_finance/data-auto-deploy/sql/source/0014_add_document_key.sql) | Pre-existing draft document identity migration. Exercised locally. Existing bank and card identities stay unchanged. |
| [0015](../../personal_finance/data-auto-deploy/sql/source/0015_add_investment_email.sql) | Coin investment emails and order storage. Exercised locally. |
| [0016](../../personal_finance/data-auto-deploy/sql/source/0016_create_trade_source_tracker.sql) | New draft trade table and active PDF claim guard. PostgreSQL verification pending. |
| [0017](../../personal_finance/data-auto-deploy/sql/source/0017_create_charge_source_tracker.sql) | New draft component table using the guard from 0016. PostgreSQL verification pending. |
| [0018](../../personal_finance/data-auto-deploy/sql/source/0018_create_asset_source_tracker.sql) | New draft holding and movement table using the same guard. PostgreSQL verification pending. |

The original plan proposed sharing `investment_source_tracker` between trades
and Coin. The isolated implementation had already introduced that table with
Coin-only constraints and an investment-email guard. The latest drafts use
separate trade, charge and asset tables. This is a design deviation for review.
No existing migration was edited for these changes. Keep one migration per
review and verify numbering against the target branch before merging.

- [Typed records](../../personal_finance/book_keeper/investments/records.py)
  and [StatementResult](../../personal_finance/book_keeper/statement_readers/models/statement_result.py)
  add optional ordered collections. The [service](../../personal_finance/book_keeper/statement_readers/statement_extraction_service.py)
  accepts non-cash results. Review the grouped local API's date and decimal
  serialization with downstream callers.
- [Serialization](../../personal_finance/book_keeper/database_writer/serialization.py)
  introduces `investment-pdf-v1` for these new PDF records and includes
  metadata and ordered rows. Source positions distinguish repeated equal
  executions. Filename changes should not defeat document identity. A changed
  fingerprint under the same identity must surface as a conflict.
- The [Aurora writer](../../personal_finance/book_keeper/database_writer/aurora_writer.py)
  prepares bounded batches and inserts child records under the same claim and
  transaction before marking the statement complete. Verify the SQL, privileges,
  row counts, failure paths and behavior on redelivery against real PostgreSQL.
- The [recovery guard](../../personal_finance/book_keeper/recover.py),
  [fake database](../../tests/book_keeper/fake_database.py) and recovery test
  were updated for the new child tables. No recovery command was executed.

## 2B.6 Coverage and review artifacts

The [coverage query](../../personal_finance/data-auto-deploy/review/investment_coverage.sql)
covers ledger and Coin outcomes, monthly counts, interior missing periods and
unchecked documents. Email attachment outcomes live outside Aurora. Add the
new document families and rounding exceptions before claiming full coverage.
A missing month outside the observed range cannot be inferred. Cross-source
matching, a ledger, cost basis, capital gains, valuation and dashboards remain
outside Phase 2B.

The [patch index](../../patches/README.md) describes the nine diffs in
`investment-review.zip`. They cover layout hardening, documentation, the
initial PostgreSQL tests, funds and attachment selection, reconciliation
helpers, Coin, asset checks, coverage and the weekly reader. They depend on
the pre-existing Phase 2B draft. **The ZIP stops at patch 09.** It excludes
the new signature handling, contract reader, record classes, later writer
changes, migrations 0016–0018 and this document. The current source is in the
isolated folder. Preserve it before cleaning the ignored workspace.

## Recommended order when implementation resumes

1. Add the missing synthetic contract reader fixture. Test buy and sell
   executions, partial fills, equal rows, altered values, unknown rows,
   malformed headings, precise weighted averages and both sides of the
   permitted net difference. Test the PDF signature change independently.
2. Verify migrations 0001–0018 on disposable PostgreSQL 16 with the writer
   role. Include replay under a new name, post-commit redelivery, a
   quantity-only correction, a changed charge, lost claims and failures after
   trade insertion and in the last asset batch. Assert that failed writes
   leave no child rows. Check recovery refusal for each table.
3. Implement the CAS reader against approved synthetic layouts. Test account
   transitions, split tables, alternative holdings, movement equations,
   contradictory totals, missing pages and unsupported disclosures. Exercise
   the registry and complete writer path before reporting success.
4. Extend coverage, rerun the full suite and repeat performance measurements
   with the actual CAS parser. Update the proposal, validation report,
   changelog and incremental patches after tests pass.
5. Keep producers disabled pending review. A live pilot needs a bounded date
   range, storage decisions, consumer readiness and separate authorization.
   No cloud operation is part of this handoff.

For a repeatable offline run from the isolated root with the existing Python
3.14 environment, use the following PowerShell command. It creates a fresh
temporary test directory and keeps the repository network block intact.

```powershell
$testDir = Join-Path $PWD ("tmp/test-" + [guid]::NewGuid().ToString("N"))
..\..\pfin\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --basetemp=$testDir --tb=short -rs
```

The [standalone PostgreSQL test](../../tests/data_auto_deploy/postgres_identity.py)
is separate from pytest. It needs its disposable local server setup and
additional cases for the latest writer. Do not use a deployed database for
these tests.
