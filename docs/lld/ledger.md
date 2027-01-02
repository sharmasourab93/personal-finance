# Low-level design: ledger

How the ledger job works in detail. The [architecture](../architecture.md#73-from-evidence-to-the-ledger) has the overview, the
[data model](../data-model.md#3-ledger-what-it-means) has the tables, and the
[module README](../../personal_finance/ledger/README.md) introduces the code.

## Contents

1. [Stages](#1-stages)
2. [How a category is chosen](#2-how-a-category-is-chosen)
3. [Matching](#3-matching)
   - [3.1 Alerts and statements](#31-alerts-and-statements)
   - [3.2 Days between two records](#32-days-between-two-records)
   - [3.3 Salary, loan and refunds](#33-salary-loan-and-refunds)
4. [Assets](#4-assets)
   - [4.1 Evidence of each kind](#41-evidence-of-each-kind)
   - [4.2 Identifiers](#42-identifiers)
5. [Open records](#5-open-records)
6. [Runs](#6-runs)
   - [6.1 Starting and resuming](#61-starting-and-resuming)
   - [6.2 Trying again](#62-trying-again)
7. [Checks](#7-checks)
8. [Start the job](#8-start-the-job)
9. [Read the logs](#9-read-the-logs)

## 1. Stages

| # | Stage | What it does |
|---|---|---|
| 1 | `add_rows` | Adds new bank and card rows, alerts and typed cash. An alert and its statement row share one row. |
| 2 | `use_due_links` | Marks payments that a person linked as lent, returned, borrowed or repaid |
| 3 | `match_transfers` | Pairs card bills with bank payments, and both sides of an own transfer |
| 4 | `match_income_and_loan` | Finds the bank row of each payslip, and splits each loan instalment |
| 5 | `fill_assets` | Adds what was bought or sold, and links it to its payment |
| 6 | `match_refunds` | Links a refund to the purchase that it gives back |
| 7 | `apply_rules` | Uses the approved rules on what is left |
| 8 | `fill_cash_and_deposits` | Adds withdrawals, cash deposits and fixed deposits |
| 9 | `give_likely_type` | Gives the rest a likely type, still `not_sure` |
| 10 | `check` | Stops if a source row is missing, runs the checks and counts what a person must decide |

Matching comes before rules, because text can mislead. If a stage fails, the later ones do not run.

## 2. How a category is chosen

The first answer wins:

| Order | Who decides | Status |
|---|---|---|
| 1 | A person | `confirmed`. The job never changes it. |
| 2 | A match with another record | `suggested`, until this kind of match is trusted |
| 3 | An approved rule | `confirmed` |
| 4 | The likely type | `not_sure`, or `suggested` for small amounts |

- A later match replaces a rule or a likely type, because a record can arrive after its payment.
- A rule for spending is never used on money that comes in, and the other way round.
- An unknown credit is never guessed as income.
- Every change is kept in `ledger.decisions`.

| Type | Meaning |
|---|---|
| Self transfer | Between own accounts, or a card bill. Never income or spending. |
| Investment, redemption | Money that goes into an asset, or comes back from it |
| Withdrawal, deposit | Cash taken from a bank account, or paid into it |
| Transfer | Money lent to or borrowed from a person |
| Loan repayment | The principal part of an instalment. Its interest is an expense. |
| Refund | Lowers the category of its purchase. Never income. |
| Income, expense, other, not sure | As the name says |

## 3. Matching

Two records match only when the amount is equal and there is one candidate. Two candidates wait for a person.

### 3.1 Alerts and statements

An alert finds its statement row by the same account, currency, direction and amount, and then in this order:

1. The same reference number
2. The same day and the same name
3. The only candidate on that day, and then the only one within 3 days
4. Equal payments on one day each take one of the equal rows

**Several accounts or cards at one bank.** With one account, every row of the bank belongs to it. For a second one, a person adds
it to `accounts`, and lists the last four digits of both in `account_numbers`. An add-on or a replaced card is one more number of
the same account. From then on:

- Two records of different accounts are never matched, and a transfer between two accounts of one bank is found.
- Two equal alerts of different accounts are two payments, and neither is a duplicate.
- A statement covers only the alerts of its own account, so the others stay in the totals.
- A number that is not listed, or fits two accounts, stays unknown. Its rows are treated as before, and the check
  `account number` shows it.
- A statement without rows names no account. It covers no alerts, and its balance is not compared.

Fixed deposits are still matched for the whole bank.

The row keeps its category when the statement arrives. An alert that seems to repeat another one is marked as
`suspected_duplicate` and left out of the totals until its statement shows what is right. Set the record to `ignored` when the
payment is real.

### 3.2 Days between two records

| Match | At most |
|---|---|
| Between own bank accounts | 3 days |
| Bank to card, broker or US account | 5 days |
| Payslip to salary credit | 10 days from the end of the month |
| Bank to PPF | 10 days |
| Gold bill to its payments | 21 days |
| Refund to an earlier purchase | 180 days |

### 3.3 Salary, loan and refunds

- **Salary:** the bank credit equals the net pay of the payslip to the paisa. The other lines stay in the payslip rows.
- **Loan:** the bank row is split once into principal, interest and a fee of at most 1%. The parts add up to the payment.
- **Refund:** it is linked to the closest earlier purchase of the same amount, account and shop. A refund of only a part stays
  unlinked.

## 4. Assets

One chain: **payment → what was bought → what is owned.** `fill_assets` adds what is new and corrects what changed, but never
an entry with a confirmed link. Everything before 1 April 2025 is one opening entry for each asset.

### 4.1 Evidence of each kind

| Asset | Added when this is loaded | Payment |
|---|---|---|
| Funds | The order email or the CDSL statement | Bank row |
| Shares and ETFs | The contract note | Broker cash |
| PPF | The PPF row | Bank row |
| Bonds | The bond row | Bank row or broker cash |
| US cash and funds | The row of the US account | Bank row, then US cash |
| Gold and silver | The purchase row | Bank, card or cash rows |
| EPF | The payslip of the month | None. Taken from salary, or paid by the employer. |
| NPS | The NPS row and the payslip of the month before | None from salary. A bank row for an own deposit. |
| Employer shares | The share plan row and the payslip | None |

Nothing is added from half of the evidence. A payslip without its NPS row waits, and so does an NPS row without its payslip.

### 4.2 Identifiers

A person adds each asset first. Its `identifiers` connect it to the rows:

| Kind | Identifier |
|---|---|
| Metals | `metal:gold:22`, `metal:silver:999` or `metal:silver:unknown` |
| Funds | The ISIN, and each name in the emails, with only its capital letters and digits |
| Shares and ETFs | The ISIN |
| PPF and EPF | `ppf:self`, `epf:employee`, `epf:employer` |
| NPS | `nps:TIER:SCHEME`, such as `nps:1:E` |
| Bonds | `bond:CODE`, with the code in `source.bonds` |
| US account | `us:SYMBOL`, and `us:cash:USD` |
| Employer shares | `plan:SYMBOL:employee` and `plan:SYMBOL:employer` |
| Broker cash | `broker:zerodha` |

## 5. Open records

A record that cannot be used waits in `ledger.open_records` with a reason. The others continue, and each run tries it again.

| Reason | What a person should do |
|---|---|
| `salary_missing`, `payslip_missing`, `payslip_differs` | Load the payslip, or find its bank credit |
| `instalment_missing`, `instalment_differs` | Find the bank row of the instalment, or correct the schedule |
| `asset_missing` | Add the asset, or its new name to `identifiers` |
| `bill_missing`, `item_missing`, `bill_incomplete`, `weight_missing` | Complete the metal records |
| `payments_differ` | Find the payment that is missing or wrong |
| `payment_missing`, `order_missing` | Find the other side of the purchase, sale or payment |
| `units_missing`, `statement_missing`, `symbol_missing` | Load or complete the source row |
| `repayment_missing` | Type the repayment of a closed bond |
| `units_differ` | Compare the units with the last CDSL or NPS statement |
| `opening_below_zero` | More was sold than bought before the ledger begins |
| `interest_included` | Split the payment into principal and interest |
| `source_changed`, `source_gone` | Look at the link again, because its source row changed |
| `suspected_duplicate` | Wait for the statement, or set it to `ignored` |

A stage fails as a whole when more than 5% of its records fail, and at least ten.

## 6. Runs

### 6.1 Starting and resuming

`ledger.runs` is the lock, and allows one run at a time. A run writes all its stages to `run_stages` before it starts, and each
stage saves its rows and its `done` mark together.

| Last run | The next start |
|---|---|
| Completed, or abandoned by a person | Begins a new run |
| Failed or crashed | Continues the same run at the first stage that is not done. A full run then does a new one too. |
| Only open records, and a full run is asked for | Replaces it with a full run |
| Failed because source rows were missing | Repeats every stage of the same run |
| Still running | Stops. A crashed run blocks others for 20 minutes after its last stage began. |

A run has a cutoff, the time at which it began. Statement rows and alerts that arrive later wait for the next run.
A continued run keeps its old cutoff, which is why a new run follows it. If the time is too short for both, the start fails, and the
next one goes on.

### 6.2 Trying again

| Cause | What happens |
|---|---|
| Temporary, such as the database waking up | The stage is tried up to three times |
| A write that timed out | The stage first checks whether its `done` mark was saved |
| An error in the code or the data | The run stops, and a person starts it again after the fix |

## 7. Checks

`ledger.v_checks` has one row for each thing that was compared. `NOT CHECKED` means that there was nothing to compare, and is
never a good result.

| Check | Compares |
|---|---|
| `account balance` | The ledger with the last printed balance of each account and card. Alerts count on days without a statement. |
| `account number` | The numbers on the documents with `account_numbers` |
| `cash in hand` | That cash is never below zero |
| `money owed` | That a due is not below zero, and that a closed one is zero |
| `loan schedule` | The balance after each instalment |
| `both sides of a transfer` | Transfers that only a rule recognised, and no person confirmed |

## 8. Start the job

Use the [Invoke Scheduled Event](../../.github/workflows/invoke-email-discovery.yml) pipeline:

| Event | What it does |
|---|---|
| `LEDGER_CHECK` | Counts what would change, and saves nothing |
| `LEDGER_RUN` | Adds every new row, or continues a run that did not finish |
| `LEDGER_OPEN_RECORDS` | Tries only the records that wait |
| `LEDGER_ABANDON` | Gives up a run that did not finish |

**The first time** in an environment: apply the migrations, deploy the ledger stack and then EventBridge, and send
`LEDGER_CHECK`. Then send `LEDGER_RUN` twice. The second run must add nothing.

## 9. Read the logs

Each line of the log is JSON with an `event`:

| Event | Shows |
|---|---|
| `ledger_requested`, `database_ready` | What was asked for, and how long Aurora took to wake up |
| `ledger_run_started`, `ledger_run_resumed` | The run number, and how many stages were done already |
| `ledger_new_rows_follow` | An old run is finished, and a new one begins |
| `ledger_stage_started`, `ledger_stage_finished` | Each stage with its counts and its time |
| `ledger_stage_retried`, `ledger_stage_failed`, `ledger_start_failed` | The reason, and the line of code |
| `ledger_finished` | The counts of the whole run |

The [monitoring guide](../monitoring.md#ledger) explains each reason.
