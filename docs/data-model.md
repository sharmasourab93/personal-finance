# Data model

Two databases hold different kinds of data. DynamoDB tracks which emails were found and extracted. Aurora PostgreSQL holds
the documents, what they mean and the gains. This page covers what is stored, and what stops it from being wrong. The
[architecture](architecture.md) shows how the data gets there.

## Contents

1. [Layers](#1-layers)
2. [Source: what the documents say](#2-source-what-the-documents-say)
   - [2.1 Documents and transactions](#21-documents-and-transactions)
   - [2.2 Investments, pension and salary](#22-investments-pension-and-salary)
   - [2.3 Typed by a person](#23-typed-by-a-person)
3. [Ledger: what it means](#3-ledger-what-it-means)
   - [3.1 Alerts and statements](#31-alerts-and-statements)
4. [Gains](#4-gains)
5. [Analytics: views for reading](#5-analytics-views-for-reading)
6. [Source checks](#6-source-checks)
7. [DynamoDB](#7-dynamodb)
8. [Identity](#8-identity)
9. [Rules and what enforces them](#9-rules-and-what-enforces-them)
10. [Money](#10-money)
11. [Schema changes](#11-schema-changes)

Everything here exists on `dev`, up to migration `0064`.

## 1. Layers

| Schema | Purpose | Filled by |
|---|---|---|
| **`source`** | What each document says, unchanged | BookKeeper. A person types what no document gives. |
| **`ledger`** | What the transactions mean, what is owned, and the gains | The ledger job and the gains command. A person adds rules, accounts, assets and decisions. |
| **`quality`** | Checks of the source tables | Views, and findings that a person explained |
| **`analytics`** | Summaries for reading | Views only |

Source rows are kept as evidence. Categories and corrections belong in `ledger`, so a mistake there never changes the
original record. See [decision 0007](adr/0007-evidence-and-meaning-apart.md).

**Why a ledger is needed.** Adding up source rows would overstate spending, because one event can appear in several
documents:

| Event | How it is counted twice | What the ledger does |
|---|---|---|
| Credit card payment | Purchases on the card, then the payment from the bank | Matches the payment to the card |
| Transfer between own accounts | A debit in one account and a credit in another | Matches both sides |
| Money sent to a broker | The transfer, then the purchase | Counts one investment |
| Refund | A purchase and a later credit | Links the refund to the purchase |
| Alert | The alert, then the statement row | Both share one ledger row |

## 2. Source: what the documents say

### 2.1 Documents and transactions

```mermaid
erDiagram
    bookkeeper_tracker ||--o{ source_tracker : "contains"
    bookkeeper_tracker |o--o{ bookkeeper_tracker : "duplicate of"
    bookkeeper_messages }o..o{ bookkeeper_tracker : "refers to"
    bookkeeper_tracker ||--o| transaction_notifications : "contains"

    bookkeeper_messages {
        text sqs_message_id PK
        text processing_status
        int receive_count
        jsonb statement_revisions
    }
    bookkeeper_tracker {
        uuid statement_uuid PK
        text s3_key UK
        text s3_version_id UK
        text document_type
        text document_key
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
        text verification_status
    }
```

Only the main columns are shown. The dotted line is a reference by S3 identity, not a foreign key.

| Table | One row is |
|---|---|
| `bookkeeper_messages` | A message delivered to BookKeeper |
| `bookkeeper_tracker` | One version of a document, with its processing state |
| `source_tracker` | One transaction as printed on a bank, card or broker statement |
| `transaction_notifications` | One email alert. It is always `PROVISIONAL` here. The ledger [joins it to its statement row](#31-alerts-and-statements). |

- A document moves from `IN_PROGRESS` to `COMPLETED`, `DUPLICATE`, `FAILED` or `RETRYABLE_FAILED`. Either failed state can be
  claimed again.
- `document_type` is `STATEMENT`, `NOTIFICATION` or `INVESTMENT_EMAIL`.
- `v_statement_summary` compares the saved totals of bank and card statements with the printed ones.

### 2.2 Investments, pension and salary

These rows come from documents, apart from typed rows of the US account. A trigger refuses rows without an active claim, and
the BookKeeper Lambda only adds rows.

| Table | One row is | Keep in mind |
|---|---|---|
| `investment_source_tracker` | One fund order in a Coin email | Equal rows are kept. Two emails are separate evidence, even with the same values. |
| `trade_source_tracker` | One trade in a contract note | A derivative has a `contract` instead of an `isin` |
| `charge_source_tracker` | One charge for a segment, with the printed sign | A charge that is not printed is not stored |
| `asset_source_tracker` | One holding, movement, pledge or fund row in a CDSL statement | A movement is never a purchase. A March statement repeats the whole year, so do not add movements across statements. |
| `pension_source_tracker` | One contribution (`receipt`), its units (`allotment`), a `charge`, a switch or a `holding` of NPS | An allotment is the split of a receipt. Read `v_pension_movements`, which picks one source for each month. |
| `retirement_transactions` | One entry of a PPF statement or an EPF passbook: an opening balance, a deposit, interest, a transfer or a withdrawal | A PPF deposit points to its bank row, and an EPF contribution to its salary slip. Interest has neither. `v_retirement_balances` adds up each account. |
| `salary_source_tracker` | One `earning`, `deduction` or `employer` line of a slip | Net pay is in the document metadata, and is the same money as the bank credit |
| `us_transactions` | One movement in the US account, in dollars | From an email, or typed. `v_us_cash` is an estimate until the yearly tax is typed in. |

- The printed cells are kept in `raw_cells`. `NULL` means that nothing was printed, never zero.
- A security that a CDSL statement leaves out is not a holding of zero.

### 2.3 Typed by a person

These records have no document that the system can read. They are loaded from private files.

| Table | One row is | Compared with |
|---|---|---|
| `investment_transactions` | One purchase or sale of a fund or share, with its account, price, fees and proof | Emails, contract notes and CDSL. A corrected row keeps the typed values and the reason. |
| `bonds`, `bond_transactions` | A bond, and each `buy`, `sell`, `interest` or `repayment` | The bank row in `bank_record_id` |
| `share_plan_transactions` | Shares bought through an employer | The amount on the slip |
| `metal_purchases`, `metal_items` | A purchase of gold or silver, and each item held | The ledger adds up bills and payments. An item without a purchase is `inherited` and has no cost. |
| `loan_payments` | One instalment, split into principal and interest | The bank row |
| `holding_changes` | What was held before the records start, and splits, bonuses and demergers | `v_holding_changes_check`: moved cost must add up to zero |
| `fund_prices` | The official price of a fund on one day | **On hold.** Filled once from AMFI with `python -m ledger.load_prices`. Until the dashboard is built, only prices printed in own documents count, so nothing new is built on it. |

**Most of these rows repeat money** that is already in a slip or a bank statement, so never add them together.

Views: `v_investment_returns`, `v_bond_holdings`, `v_retirement_balances`, `v_epf_salary_check`, `v_share_plan_holdings`,
`v_share_plan_salary_check`, `v_metal_items`, `v_loan_payments`, `v_holding_changes_check`, `v_us_holdings`, `v_us_cash`,
`v_salary_by_month` and `v_salary_by_year`. The [review queries](../personal_finance/data-auto-deploy/review) list gaps and
suggest bank rows.

## 3. Ledger: what it means

```mermaid
erDiagram
    source_tracker |o--o{ transactions : "statement row"
    transaction_notifications |o--o{ transactions : "alert"
    cash_transactions |o--o{ transactions : "cash row"
    categories |o--o{ transactions : "sorted as"
    category_rules |o--o{ transactions : "chosen by"
    categories |o--o{ category_rules : "gives"
    transactions |o--o{ decisions : "every change"
    transactions ||--o{ links : "pays"
    asset_entries |o--o{ links : "purchase or sale"
    accounts |o--o{ links : "card bill or transfer"
    dues |o--o{ links : "lent or owed"
    assets ||--o{ asset_entries : "goes up or down"
    categories ||--o{ assets : "kind"
```

The first two tables are in `source`. A ledger row points to them and never changes them.

| Table | Holds | Added by |
|---|---|---|
| `transactions` | Each bank, card, alert and cash transaction, with its category and the reason for it | Job |
| `links` | Which payment belongs to which card bill, transfer, asset or due | Job or person |
| `cash_transactions` | Cash withdrawn, deposited, spent and received | Job, and a person for what was bought |
| `fixed_deposits` | Money put into fixed deposits, and what came back | Job |
| `assets`, `asset_entries` | What is owned, and each time it goes up or down | A person adds the asset, and the job its entries |
| `categories`, `category_rules` | The names, and the patterns that map a description to one | Migration, person |
| `accounts` | Own bank accounts and cards, with an opening balance | Person |
| `dues` | Each person or loan that owes money or is owed money | Person |
| `decisions` | Every change of a category or a rule | Triggers, so manual changes are kept too |
| `runs`, `run_stages` | Each run of the job, which is also its lock and its resume point | Job |
| `open_records` | Records that failed or wait for their other half | Job |

The [migrations](../personal_finance/data-auto-deploy/sql/ledger) list every field. Start reading with these views:

| View | Shows |
|---|---|
| `v_transactions` | One readable line for each transaction |
| `v_checks` | What must always be true. `NOT CHECKED` means that nothing could be compared. |
| `v_account_balances`, `v_bank_balances` | The balance of each account, and the last printed one |
| `v_cash`, `v_fixed_deposits` | Cash in hand, and the total in deposits |
| `v_dues`, `v_due_payments`, `v_written_off` | What is still owed, the payments behind it, and what was given up |
| `v_descriptions` | Every description, with how often it was seen |

A linked source row cannot be deleted. Adding a column to `source` works, but the type of a column that a view uses cannot
change until the view is replaced. BookKeeper does not use this schema.

### 3.1 Alerts and statements

`v_transactions.match_state` compares alerts with statements:

| State | Meaning |
|---|---|
| `matched` | An alert and its statement row |
| `statement only` | There was no alert |
| `unmatched` | An alert that waits for its statement |
| `review` | A statement covers the date of the alert, but the alert is not linked to a row |
| `cash` | Spent or received in cash, so no statement shows it |

## 4. Gains

**Question it answers:** when something was sold, how much was earned or lost on it?

The same fund or share is often bought several times at different prices. So for each sale, the calculation finds out *which*
units were sold: always the ones that were bought first in that account.

| Made-up example | Units | Price | Money |
|---|---|---|---|
| Bought in June | 100 | 10 | 1,000 paid |
| Bought in January | 100 | 12 | 1,200 paid |
| **Sold in August** | 120 | 13 | 1,560 received |

- The sale uses all 100 units of June (1,000) and 20 units of January (240), so they cost 1,240.
- **Gain: 1,560 − 1,240 = 320.**
- 80 units of January are left. They cost 960 and wait for the next sale.

It does the same for funds, shares, bonds and US shares, and includes the fees. For what CDSL holds, it also compares the
units and the cost that are left. Each gain keeps its proof: the order, contract note or bank row behind it. It does not calculate tax.

```mermaid
erDiagram
    runs ||--o{ gain_calculations : "based on"
    gain_calculations ||--o{ entry_details : "contains"
    gain_calculations ||--o{ gain_lots : "contains"
    asset_entries ||--o{ entry_details : "proven by"
    holding_accounts |o--o{ entry_details : "held in"
    entry_details |o--o{ gain_lots : "bought or sold"
    gain_calculations ||--o{ year_closes : "approved for a year"
    assets |o--o{ outside_gains : "reported gain"
```

| Table | Holds | State |
|---|---|---|
| `holding_accounts` | Demat accounts, folios and the US account, added by a person | Filled |
| `gain_calculations` | Each calculation, with the ledger run it is based on | Filled |
| `entry_details` | The date, price, money and fees of each purchase and sale, and what proves them | Filled |
| `gain_lots` | Which purchase each sale used, with its cost and gain | Filled |
| `outside_gains` | Totals of official reports, to compare with | Empty |
| `year_closes` | The years that a person approved | Empty |

The units that were bought first in an account are sold first. An empty cost means unknown, not zero. A person starts the
calculation after a ledger run, from `personal_finance/`, with AWS credentials and `AURORA_CONNECTION`:

```shell
python -m ledger.calculate_gains         # shows the result and saves nothing
python -m ledger.calculate_gains --save
```

- It saves a new calculation only when the result changed, and never changes an old one.
- It needs the accounts in `holding_accounts`. Their names are the same as in `investment_transactions`. Their identifiers
  are the numbers that CDSL prints, `broker:zerodha` for the account of the broker, and `us` for the US account.
- The screen shows private totals, so never run it where the output is kept.

The [gains page](proposals/investment-gains.md) explains the rules and each reason.

## 5. Analytics: views for reading

A view stays in `ledger` when the ledger needs it to match, check or decide. A view that is only for reading is in
`analytics`. The ledger never reads from `analytics`.

| View | Shows |
|---|---|
| `v_monthly_summary`, `v_yearly_summary` | Income, expenses, saved, invested and redeemed, one row for each month or year. Emergency deposits are apart, because the bank moves them by itself. |
| `v_yearly_sheet` | One line for each category, with a column for each month from April to March. It also has the lines of the payslips, which are not added to the income. |
| `v_breakdown` | Money by financial year, month, type, category and sub-category |
| `v_summary_lines` | The lines behind the summaries and the sheet |
| `v_holdings` | The units of each asset, with the ones still held first |
| `v_investment_transactions` | Every purchase, sale and other change of an asset |
| `v_card_spends` | The monthly spending on each card. It reads only `source`. |

**Gains are not in these views yet.** A sale still counts whole as redeemed.

## 6. Source checks

The `quality` schema shows whether the saved records agree with each other. It never changes them.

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

## 7. DynamoDB

| Table | Key | Holds |
|---|---|---|
| `EmailLabels` | Connection and label ID | The labels to scan, their checkpoints and the S3 folder of each one (`s3_path`). PDF passwords stay in SSM. |
| `EmailTransactions` | Connection and message ID | Message details and extraction state |

DynamoDB fits here because the lookups are by key, and its stream starts extraction for each new email.

## 8. Identity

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

**Investment documents and salary slips use a document key instead of the filename.** It is a hash of the reader and the
account, with the period or the document number, because filenames do not identify a corrected document. A changed document
with the same key is a conflict.

## 9. Rules and what enforces them

| Rule | Enforced by |
|---|---|
| A file version has one statement record | Unique constraint |
| Only one completed statement per filename, fingerprint or PDF in a bucket. Investment documents and salary slips use their document key instead of the filename. | Partial unique indexes |
| A row position appears once per statement | Unique constraint |
| An email alert is saved once | Unique message key |
| A duplicate points to another statement and cannot receive rows | Check constraint and trigger |
| Only the current claim holder can save | Claim token and lease, checked inside the transaction |
| A statement and its rows are saved together or not at all | One database transaction |
| Amounts are finite and not negative | Check constraint; `direction` holds debit or credit |
| The BookKeeper Lambda does not change or delete saved rows | Its code, which only adds them |
| Totals agree with the printed statement | Reader code, where the layout supports it |

Source: [migrations](../personal_finance/data-auto-deploy/sql/source),
[aurora_writer.py](../personal_finance/book_keeper/database_writer/aurora_writer.py)

**Why several layers of protection?** Leases stop two workers handling the same
file. Database locks stop two different files with matching contents from being
saved together. Unique indexes catch anything the first two miss.

## 10. Money

Amounts are `Decimal` in Python and `numeric` in PostgreSQL. They are sent to the
database as text, so no value passes through a float. The separate `to_dict`
output uses floats and is not used for saving.

Source: [serialization.py](../personal_finance/book_keeper/database_writer/serialization.py)

## 11. Schema changes

Migrations are numbered SQL files. Each applied file is recorded with its
checksum in `deployment.schema_migrations` and can never be edited afterwards.
See the [contributing guide](../CONTRIBUTING.md#change-the-database-schema).
