# Data model

Two databases hold different kinds of data. DynamoDB tracks which emails were
found and extracted. Aurora PostgreSQL holds statements and their transactions.
This document covers what is stored, and what stops it from being wrong.

## Layers

| Layer | Purpose | Status |
|---|---|---|
| **Source** | What each statement says, unchanged | Deployed |
| **Ledger** | What the transactions mean, with transfers matched | Tables written. Nothing fills them yet. |
| **Analytics** | Summaries for reporting | First views written. Most need the ledger to be filled. |

Source rows are kept as evidence. Categories and corrections belong in later
layers, so a mistake there never changes the original record.

## Aurora: `source` schema

```mermaid
erDiagram
    bookkeeper_tracker ||--o{ source_tracker : "contains"
    bookkeeper_tracker |o--o{ bookkeeper_tracker : "duplicate of"
    bookkeeper_messages }o..o{ bookkeeper_tracker : "refers to"
    bookkeeper_tracker ||--o| transaction_notifications : "contains"
    source_tracker |o--o{ transaction_notifications : "confirms"

    bookkeeper_messages {
        text sqs_message_id PK
        text processing_status
        uuid processing_token
        int receive_count
        jsonb statement_revisions
    }
    bookkeeper_tracker {
        uuid statement_uuid PK
        text s3_bucket UK
        text s3_key UK
        text s3_version_id UK
        text document_type
        text status
        uuid claim_token
        timestamptz lease_expires_at
        text statement_fingerprint
        text pdf_sha256
        uuid duplicate_of FK
    }
    source_tracker {
        bigint source_record_id PK
        uuid statement_uuid FK
        text source_row_locator
        text transaction_hash
        date transaction_date
        text direction
        numeric amount
        text currency
        jsonb raw_fields
    }
    transaction_notifications {
        uuid notification_id PK
        uuid document_id FK
        text message_key UK
        date transaction_date
        text direction
        numeric amount
        text currency
        text verification_status
        bigint matched_source_record_id FK
    }
```

Only the main columns are shown. The dotted line is a reference by S3 identity,
not a foreign key.

| Table | One row is |
|---|---|
| `bookkeeper_messages` | A message delivered to BookKeeper |
| `bookkeeper_tracker` | One version of a statement or alert file, with its processing state |
| `source_tracker` | One transaction as printed on a statement |
| `transaction_notifications` | One email alert, kept apart from confirmed transactions |

`transaction_notifications` and `document_type` come from
[migrations](../personal_finance/data-auto-deploy/sql/source) `0009` to `0012`.
They are **deployed** to dev. An alert is always `PROVISIONAL`.
Matching alerts to statements is planned.

A statement moves from `IN_PROGRESS` to `COMPLETED`, `DUPLICATE`, `FAILED` or
`RETRYABLE_FAILED`. Either failed state can be claimed again.

The view `v_statement_summary` compares saved totals with printed totals. It is
**implemented** in
[migration 0007](../personal_finance/data-auto-deploy/sql/source/0007_create_statement_summary.sql),
but not confirmed as deployed. Migration `0013` replaces it, or creates it if it
is missing, and leaves out email alerts. Do not run `0007` after `0013`.

## DynamoDB

| Table | Key | Holds |
|---|---|---|
| `EmailLabels` | Connection and label ID | The labels to scan, their checkpoints and the S3 folder of each one (`s3_path`). PDF passwords stay in SSM. |
| `EmailTransactions` | Connection and message ID | Message details and extraction state |

DynamoDB fits here because the lookups are by key, and its stream starts
extraction for each new email.

## Identity

One identifier is not enough, because each answers a different question. See
[decision 0005](adr/0005-statement-identity.md) for the reasoning.

| Question | Identifier |
|---|---|
| Is this the same delivery? | SQS message ID |
| Is this the same file version? | S3 bucket, key and version |
| Is this the same file under another name? | SHA-256 of the PDF |
| Are these the same transactions in a different PDF? | Fingerprint of the ordered rows |
| Could this be a new version of a saved statement? | Filename |
| Is this the same row? | Statement and row position |
| Is this the same email alert? | Message key, from the connection and message ID |

When a statement matches one already saved:

| Match | Result |
|---|---|
| Same PDF | Linked as a duplicate |
| Same transactions and statement details | Linked as a duplicate |
| Same filename or transactions, but something else differs | Rejected as a conflict for review |

The Email Reader changes some filenames before this check. When a different email
brings a PDF whose name is already used in the same folder, it adds a suffix to the
new file. BookKeeper then sees a new filename, so a corrected statement with changed
transactions is saved as a **second original**, not rejected.

An alert with a saved message key is linked as a duplicate if its content is the
same, and rejected as a conflict if it differs.

**Transaction hashes can repeat.** Two equal payments on one day have the same
hash and are both real, so the hash is indexed for searching but is not unique.

The filename behaviour above describes migrations through 0013. The
[investment proposal](proposals/investments.md) describes a separate
document key for investment statements. Existing bank and card statements
keep their filename rule.

### Investment drafts

Migration 0014 narrows the filename index to completed unkeyed statements.
Keyed statements use a per-bucket document key. A changed fingerprint for
the same key requires review. The legacy five-argument function remains.

Migration 0015 introduces `INVESTMENT_EMAIL`. The versioned JSON contains
one recognized report table. Each `investment_source_tracker` row keeps
the statement UUID and source position, normalized cells, exact units,
NAV, amount and the reported fee fields. Equal rows keep distinct positions.
The receipt timestamp is independent of the nullable transaction date.
A regenerated export of the same message can be linked as a duplicate.
Two messages are distinct evidence, even if their table values match.

The existing statement summary excludes these reports. The separate
[coverage queries](../personal_finance/data-auto-deploy/review/investment_coverage.sql)
use UTC receipt months for reports. Missing receipt months alone do not
establish that an investment order is missing.

| Migration | Table | One row is |
|---|---|---|
| 0016 | `trade_source_tracker` | One execution in a contract note, including equal partial fills. A derivative has a `contract` instead of an `isin` |
| 0017 | `charge_source_tracker` | One charge for a segment, with the printed sign |
| 0018 | `asset_source_tracker` | One holding, movement, pledge, fund holding or fund transaction in a CAS |

All three hold the printed cells in `raw_cells`. A `NULL` means that nothing was
printed. A movement is never a purchase, and a security that a CAS leaves out is
not a holding of zero. A March statement repeats the movements of its whole financial
year, so do not add movements across statements. A trigger refuses rows without an active claim on a
statement that has a document key. The writer role can insert rows but cannot read
their values, change them or delete them.

Migration 0019 adds `pension_source_tracker` for NPS statements, with the same trigger and
permissions. Each row is a `receipt` (one contribution), an `allotment` (its units in one
scheme), a `charge` or a `holding`. Allotments are the split of a receipt, so never
add the two together. Migration 0028 adds year-to-date (`ytd`) portal exports.
For each account, tier and month, `v_pension_movements` selects monthly evidence
first, then annual evidence, then the latest year-to-date export.
Migration 0029 adds paired `switch_out` and `switch_in` entries. They move
value between schemes without an external contribution or withdrawal. The
[pension queries](../personal_finance/data-auto-deploy/review/pension_coverage.sql) list
missing months by tier and compare monthly rows with overlapping exports.

Migration 0020 adds `salary_source_tracker` for [salary slips](proposals/salary.md), with the same
trigger and permissions. Each row is one printed `earning`, `deduction` or `employer` line.
Net pay is in the statement metadata. It is the same money as the salary credit in the bank
statement, so never add the two together. `v_salary_by_month` and `v_salary_by_year` add up
the lines.

Migration 0021 adds two tables for physical gold and silver, which are typed by hand.
`metal_purchases` has one row for each purchase, and `metal_items` has one row for each item that
is held. An item without a purchase is `inherited` and never shows a cost. `v_metal_items` gives
each item its share of the purchase, by weight. The rows are loaded from a private file.

Migration 0022 adds `bonds` and `bond_transactions` for gold bonds and corporate bonds, which are
also typed by hand. A transaction is a `buy`, `sell`, `interest` or `repayment`. Its
`bank_record_id` points to the bank row in `source_tracker` that shows the same money, so never
add the two together. `v_bond_holdings` gives the units, cost and interest of each bond. The
[bond queries](../personal_finance/data-auto-deploy/review/bond_bank_matches.sql) suggest bank
rows for a person to confirm.

Migration 0023 adds `retirement_transactions` for PPF and EPF. An EPF contribution points to its
salary slip and uses the amount on it. A PPF deposit points to its bank row. Interest is added
inside the account, so it points to neither. `v_retirement_balances` adds up each account, and
`v_epf_salary_check` compares each month with its slip. The part that an employer pays into the
pension scheme (EPS) is not in the balance.

Migration 0024 adds `share_plan_transactions` for shares bought through an employer. Units, price
and amount are in the currency of the shares, and `salary_amount` is the rupees on the slip. The
views are `v_share_plan_holdings` and `v_share_plan_salary_check`. The
[retirement queries](../personal_finance/data-auto-deploy/review/retirement_matches.sql) suggest
bank rows and list what is missing.

Migration 0025 adds `us_transactions` for the US investment account, in dollars. A row comes from
an email or is typed by hand, and a typed row has no statement. The amount is always positive and
`kind` gives the direction. A recurring order has no symbol, so `v_us_holdings` finds it by the
name of the fund. `v_us_cash` is an estimate until the yearly tax is typed in. The
[US account queries](../personal_finance/data-auto-deploy/review/us_transactions.sql) list
possible repeats, missing tax and deposits without a bank row.

Migration 0026 adds `loan_payments`, a loan schedule typed by hand. It splits each payment into
principal and interest, and points to the bank row. `v_loan_payments` compares the two amounts.

Migration 0027 adds `holding_changes` for what no document gives: the units and cost of a holding
from before the records start, and splits, bonuses and demergers. These only move cost, so
`v_holding_changes_check` lists any event that does not add up to zero.

These rows repeat money that is already in a slip or a bank statement, so never add them together.

Migrations 0014 to 0027 are applied on `dev`.

Migration 0062 adds `investment_transactions` for purchases and sales of funds and shares, typed by
hand. Each row has its date, units, price, amount, fees and proof. When a typed value was corrected,
the row keeps the typed cells and the reason. The table refuses a row whose units, price and fees do
not give its amount. An `opening` is what was held before the first known purchase.
`v_investment_returns` compares what was paid with what came back. It gives a gain and a return only
when everything is sold, and takes demergers from `holding_changes`. Bonds and the US account stay in
their own tables. [The calculation of gains](#gains) reads it too.

Migration 0063 adds `fund_prices`, the official price of a fund for each day. A person starts the
loader, which reads the files of AMFI for every fund in the ledger and in `investment_transactions`,
from its first trade until it was sold. From `personal_finance/`, with AWS credentials and
`AURORA_CONNECTION`:

```shell
python -m ledger.load_prices         # tries everything and saves nothing
python -m ledger.load_prices --save
```

It reads only what is missing, and saves all funds or none. It stops when a file has another format,
when a fund has no price for more than ten days, or when a stored price is different. A fund of a new
fund house needs its AMFI number in `ledger/prices/amfi.py`.

## Gains

A person starts the calculation of the cost and gain of each sale, after a ledger run. From
`personal_finance/`, with AWS credentials and `AURORA_CONNECTION`:

```shell
python -m ledger.calculate_gains         # shows the result and saves nothing
python -m ledger.calculate_gains --save
```

It needs the accounts in `ledger.holding_accounts`. The name is the same as in
`investment_transactions`. The identifiers are the account numbers that CDSL prints, `broker:zerodha` for
the account of the broker, and `us` for the US account. The screen shows private totals, so never run it
where the output is kept. The [design](proposals/investment-gains.md) explains the rules and each reason.

## Source checks

The `quality` schema checks the source tables from 1 April 2025. It never changes them. See the
[checks](../personal_finance/data-auto-deploy/sql/quality/0001_source_checks.sql).

| Object | Use |
|---|---|
| `v_source_checks` | One line for each check and account, without amounts. Start here. |
| `v_findings` | Every item behind those lines, with private values |
| `v_statements` | The printed balances of each bank and card statement |
| `card_limits` | Credit limits, typed by hand for statements that do not store their own. The HDFC, ICICI and SBI Card readers store it as `credit_limit` in the statement metadata. A limit that a person supplied for an old statement also has `credit_limit_source`. |
| `accepted_findings` | Findings that a person explained |

| Status | Meaning |
|---|---|
| `OK` | Nothing to do |
| `LOOK` | Something does not agree. `look_at` lists the dates. |
| `WAITING` | The bank statement for that date is not stored yet |
| `NOT CHECKED` | A figure is missing, such as a limit that is neither stored nor typed |
| `INFO` | Nothing to compare, such as a refund |

**What they cannot see:**

- An account that was never loaded.
- ICICI card balances, which are not stored. Those cards show `NOT CHECKED`.
- A card payment with unknown wording. It appears under `other card credits`.
- A credit limit that is shared by two cards.

## Rules and what enforces them

| Rule | Enforced by |
|---|---|
| A file version has one statement record | Unique constraint |
| Only one completed statement per filename, fingerprint or PDF in a bucket | Three partial unique indexes |
| A row position appears once per statement | Unique constraint |
| An email alert is saved once | Unique message key |
| A duplicate points to another statement and cannot receive rows | Check constraint and trigger |
| Only the current claim holder can save | Claim token and lease, checked inside the transaction |
| A statement and its rows are saved together or not at all | One database transaction |
| Amounts are finite and not negative | Check constraint; `direction` holds debit or credit |
| BookKeeper cannot change or delete saved rows | Database permissions for `bookkeeper_writer` |
| Totals agree with the printed statement | Reader code only, and [not for every layout](architecture.md#known-limitations) |

Source: [migrations](../personal_finance/data-auto-deploy/sql/source),
[aurora_writer.py](../personal_finance/book_keeper/database_writer/aurora_writer.py)

**Why several layers of protection?** Leases stop two workers handling the same
file. Database locks stop two different files with matching contents from being
saved together. Unique indexes catch anything the first two miss.

## Money

Amounts are `Decimal` in Python and `numeric` in PostgreSQL. They are sent to the
database as text, so no value passes through a float. The separate `to_dict`
output uses floats and is not used for saving.

Source: [serialization.py](../personal_finance/book_keeper/database_writer/serialization.py)

## Schema changes

Migrations are numbered SQL files. Each applied file is recorded with its
checksum in `deployment.schema_migrations` and can never be edited afterwards.
See the [contributing guide](../CONTRIBUTING.md#change-the-database-schema).

## Known limitations

- **A corrected statement can be saved twice.** If it arrives in another email
  under the same filename, the Email Reader renames it and the filename check does
  not see the match. Its rows are then added to those of the original.
- **Reused filenames can cause conflicts.** Different statements with the same
  filename in different folders are treated as versions of one statement, and the
  later one is rejected for review.
- **Conflicts have no review screen.** They must be investigated in the database.
- **Totals are not checked by the database.** It relies on the reader.

## Ledger tables

Migrations `ledger/0030` to `0050` create the tables, `0052` adds the log of the job, and `0064` the tables for
[gains](proposals/investment-gains.md). Nothing fills `transactions` yet. The
[ledger plan](proposals/ledger.md#fields) lists every field.

| Table or view | Holds |
|---|---|
| `categories` | The type, category and sub-category names |
| `category_rules` | Patterns that map a description to a category |
| `transactions` | Each bank, card, alert and cash transaction, with its category and the reason for it |
| `cash_transactions` | Cash withdrawn, deposited, spent and received |
| `decisions` | Every change of a category or a rule. Triggers add the rows, so manual changes are kept too. |
| `fixed_deposits` | Money put into fixed deposits, and what came back |
| `accounts` | Own bank accounts and cards, with an opening balance |
| `assets`, `asset_entries` | What is owned, and each time that it goes up or down. A person adds the assets, and the job adds the entries. |
| `dues` | Each person or loan that owes money or is owed money |
| `holding_accounts` | Demat accounts and folios, added by a person |
| `gain_calculations`, `entry_details`, `gain_lots` | Each calculation of the gains, with the proof of each purchase and sale, and which purchase each sale used. [A person starts it](#gains). |
| `outside_gains`, `year_closes` | Totals of official reports, and the years that a person approved |
| `links` | Which payment belongs to which card bill, transfer, asset or due |
| `v_bank_balances` | The last printed balance of each bank and card. It reads only `source`. |
| `v_checks` | What must always be true. `NOT CHECKED` means that nothing could be compared. |
| `v_account_balances`, `v_fixed_deposits`, `v_dues`, `v_due_payments` | The balance of each account, the total in deposits, what is still owed and the payments behind it |
| `v_transactions` | One readable line for each transaction. Start here. |
| `v_cash` | The cash in hand after each row of `cash_transactions` |
| `v_descriptions` | Every description, with how often it was seen |

`v_transactions.match_state` compares alerts with statements:

| State | Meaning |
|---|---|
| `matched` | An alert and its statement row |
| `statement only` | There was no alert |
| `unmatched` | An alert that waits for its statement |
| `review` | A statement covers the date of the alert, but the alert is not linked to a row |
| `cash` | Spent or received in cash, so no statement shows it |

The ledger points to the `source` rows and never changes them. A linked row cannot be deleted.
The views also use columns of `source`. Adding a column still works, but the type of a used column cannot
change until the view is replaced.
BookKeeper has no access to this schema.

## Analytics views

A view stays in `ledger` when the ledger needs it to match, check or decide. A view that is only for reading
is in `analytics`. The ledger never reads from `analytics`.

| View | Shows |
|---|---|
| `v_card_spends` | The monthly spending on each card. It reads only `source`. |
| `v_investment_transactions` | Every purchase, sale and other change of an asset |
| `v_holdings` | The units of each asset, with the ones still held first |
| `v_breakdown` | Money by financial year, month, type, category and sub-category |
| `v_monthly_summary`, `v_yearly_summary` | Income, expenses, saved, invested and redeemed, one row for each month or year. Emergency deposits are apart, because the bank moves them by itself. |
| `v_yearly_sheet` | One line for each category, with a column for each month from April to March. It also has the lines of the payslips, which are not added to the income. |
| `v_summary_lines` | The lines behind the summaries and the sheet |

## Planned: ledger

Adding up source rows would overstate spending, because one event can appear in
several statements.

| Event | How it is counted twice | What the ledger must do |
|---|---|---|
| Credit card payment | Purchases on the card, then the payment from the bank | Match the payment to the card |
| Transfer between own accounts | A debit in one account and a credit in another | Match both sides |
| Money sent to a broker | The transfer, then the purchase | Separate funding from investing |
| Refund | A purchase and a later credit | Link the refund to the purchase |

Foreign currency also needs the original amount and exchange rate.
