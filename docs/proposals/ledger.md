# Ledger

**In progress.** The tables are live on dev in migrations `ledger/0030` to `0050`. The job that
fills them is written in `personal_finance/ledger/`. Its
[deployment](#15-deploying-and-starting-it) is written, but nothing is deployed yet. Migrations `0052` and
`0053` add its log and its login. The [data model](../data-model.md#planned-ledger) explains why the ledger
is needed. See [all proposals](README.md).

Never add amounts, names, account references or holdings here.

**Contents:** [the plan in points](#the-plan-in-points), then the reference: [tables and fields](#tables),
[category list](#category-list), [rules](#rules) and [checks](#checks-that-must-always-pass).

## The plan in points

### 1. What the ledger does

- It says what each bank, card, alert and cash transaction **means**, and what it **belongs to**.
- It reads `source` and never changes it. Reports are in `analytics`, and the ledger never reads them.
- It covers 1 April 2025 onwards. An older holding enters as an opening amount.
- Tax, prices and the dashboard are not part of it.

### 2. When it runs

- On the 25th at 02:45 India time, for the month before. Statements and alerts are collected at 02:00 on the same day,
  and the [monthly report](monthly-quality-report.md) follows at 09:00.
- The 25th is late enough for the slowest bank statements, and for the card bills that hold the end of the month.
- A statement that arrives later is collected and added in the next month.
- It has a **check only** mode, which shows the counts and saves nothing.

### 3. The stages

Each run goes through the same stages in the same order:

| # | Stage | What it does | Writes to | Status |
|---|---|---|---|---|
| 1 | `add_rows` | Adds new bank and card rows, alerts and typed cash. An alert and its statement row share one row. | `transactions` | Written |
| 2 | `use_due_links` | Marks payments that a person linked as lent, returned, borrowed or repaid | `transactions` | Written |
| 3 | `match_transfers` | Pairs card bills with bank payments, and both sides of an own transfer | `links` | Written |
| 4 | `match_income_and_loan` | Finds the bank row of each payslip, and [splits each loan instalment](#salary-and-loan) | `transactions` | Written |
| 5 | `fill_assets` | Adds [what was bought or sold](#assets-and-their-payments), and links it to its payment | `asset_entries`, `links`, `transactions` | Written |
| 6 | `match_refunds` | Links a refund to [the purchase it gives back](#refunds) | `links`, `transactions` | Written |
| 7 | `apply_rules` | Uses the approved rules on what is left | `transactions` | Written |
| 8 | `fill_cash_and_deposits` | Adds withdrawals, cash deposits and fixed deposits | `cash_transactions`, `fixed_deposits` | Written |
| 9 | `give_likely_type` | Gives the rest a [likely type](#when-no-rule-matches), still "not sure" | `transactions` | Written |
| 10 | `check` | Stops if a source row is missing. Runs [the checks](#checks-that-must-always-pass) and counts what a person must decide. | the log | Written |

- **Matching comes before rules.** Text can mislead: an own transfer can carry a note such as "loan repayment".
- **The text can still stop a match.** When a rule reads one side as something else, such as interest, the other
  side must read as a transfer.
- If a stage fails, the later ones do not run. A card bill that was not matched could become an expense.

### 4. How a category is chosen

First the **type** is decided, then the category. The first answer wins:

| Order | Who decides | Example | Status |
|---|---|---|---|
| 1 | A person | Marked as rent | `confirmed` |
| 2 | A match with another record | The amount and date of a fund order | `suggested`, until its kind of match is trusted |
| 3 | An approved rule | `DMART` is ration | `confirmed` |
| 4 | The likely type | Unknown card purchase: expense | `not_sure`, or `suggested` for small amounts |

What each type is based on:

| Type | Based on | Where the category comes from |
|---|---|---|
| **Income** | The payslip for salary, and approved rules for bank and bond interest and dividends | The record or the rule. An unknown credit is **never** guessed as income. |
| **Investment, redemption** | A match with a fund, PPF, bond, metal or US record. Without one, an approved rule. | The **asset**, such as large cap funds or physical gold. With only a rule, "To be matched". |
| **Expense** | Approved rules on the description, and the interest part of a loan | The rule |
| **Loan repayment** | `loan_payments` splits the instalment | Principal, interest and fee are separate parts |
| **Self transfer** | Both sides are found | Own account, or card payment |
| **Transfer** | A person's link to a due | Lent, returned, borrowed or repaid |
| **Withdrawal, deposit** | An approved rule, such as `ATM` | The rule |
| **Refund** | A card credit that is not a bill payment | The rule. It never becomes income. |

- **A later match replaces a rule or a likely type,** because a record can arrive after its payment. It never
  replaces a person's choice.
- **The direction must fit.** A rule for an expense cannot be used on a credit, or one for income on a debit.
- Money sent to a broker is one investment. Buying shares with it later is not a second one.
- **The salary credit is the net pay.** Basic pay, tax and other lines stay in the payslip rows, and reports
  read them there. They are not copied into the ledger.
- Every category stores who chose it and why. Every change is kept in `decisions`.

#### Salary and loan

- **A salary equals the net pay of its payslip to the paisa,** within 10 days of the end of its month. Its text is
  not needed.
- **An instalment uses the bank row that the schedule names.** Without one, it uses the only loan payment of that
  month that fits.
- The bank row gets parts: principal, interest, and a fee for what the bank takes on top, up to 1%. A part keeps the
  bank row, and the parts must add up to it. An extra repayment gets its own part when the payment covers it.
- A payment is split once. When a person decided it, or linked it to something else, it stays whole.

| Open record | What a person should do |
|---|---|
| `salary_missing` | Find why the net pay of a payslip did not reach the bank |
| `payslip_missing` | Load the payslip, or give the credit another category |
| `instalment_missing` | Find the bank row of an instalment, or correct the schedule |
| `instalment_differs` | The payment is not the instalment of the schedule. Correct one of them, or split it by hand. |

#### Refunds

- A refund is linked to the closest earlier purchase of the same amount, in the same account, from the same shop, up
  to 180 days before it. A refund of only a part of a purchase stays unlinked.
- In a bank account the purchase must already be a known expense, because friends return equal amounts too.
- **A linked refund lowers the category of its purchase,** in the month of the refund. Other refunds have their own
  line in `v_breakdown`. Either way, expenses less refunds give the same total.

### 5. Investments and assets

One chain: **payment → what was bought → what is owned.**

- `transactions` holds the payment, `asset_entries` what was bought or sold, and `assets` what is owned.
- `links` joins the payment to the entry. One purchase can have several payments.

What must be loaded before an entry is added:

| Asset | Added when this is loaded | Then checked against | Payment |
|---|---|---|---|
| Funds | The order email or the CDSL statement | CDSL units | Bank row |
| Shares and ETFs | The contract note | CDSL units | Broker cash |
| PPF | The PPF row | The bank | Bank row |
| Bonds | The bond row | The interest received | Bank row or broker cash |
| US cash and funds | The US account file | The deposit | Bank row, then US cash |
| Metals | The purchase row | The item list | Several bank, card or cash rows |
| **EPF** | **The payslip of the month** | `retirement_transactions` | None. Taken from salary, or paid by the employer. |
| **NPS** | **The NPS transaction and the payslip of that month** | The units in the NPS statement | None from salary. A bank row for an own deposit. |
| Employer shares | The share plan row and the payslip | The payslip amounts | None |

- **Nothing is added from half of the evidence.** With a payslip but no NPS transaction, the month waits. With
  an NPS transaction but no payslip, it waits too.
- **An NPS transaction belongs to the payslip of the month before.** This fits all 18 transactions since April
  2025. The amount alone cannot decide, because it is the same in most months.
- The NPS amount can be slightly lower than the payslip, by about 0.3% in 2025. Up to 0.5% is accepted, and the
  difference is stored as a charge. A larger one goes to review.
- NPS arrives some weeks after the payslip, and every waiting month is listed as an open record.

#### Assets and their payments

`fill_assets` compares all asset rows with the ledger in each run. It adds what is new and corrects what changed.

- **A person adds each asset first,** with private SQL. An unknown fund or share is reported as `asset_missing`.
  A kind without any asset is not read, so each kind can be switched on alone.
- **`identifiers` connects an asset to its rows:**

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

- **Everything before 1 April 2025 becomes one opening entry** for each asset.
- **A payment is linked only when there is no doubt:** the source names the bank row, or one amount fits, or one
  set of orders adds up to it. Gold bills and their payments are added up when they are at most 21 days apart.
- **A linked payment takes the category of the asset.** A payment for assets of several categories keeps its own.
- A bond repayment can contain the last interest, up to 5%. It is linked and reported as `interest_included`, so
  that a person can split it.
- Fund units that CDSL shows without an order email are added without an amount.
- An entry with a confirmed link never changes by itself.

| Open record | What a person should do |
|---|---|
| `asset_missing` | Add the asset, or its new name to `identifiers` |
| `bill_missing`, `item_missing`, `bill_incomplete`, `weight_missing` | Complete the metal records |
| `payments_differ` | Find the payment that is missing or wrong. The bills and payments do not add up. |
| `payment_missing`, `order_missing` | Find the other side of the purchase, sale or payment |
| `payslip_missing`, `payslip_differs`, `units_missing`, `statement_missing`, `symbol_missing` | Load or complete the source row |
| `repayment_missing` | A closed bond still has units. Type its repayment. |
| `units_differ` | The units do not agree with the last CDSL or NPS statement |
| `opening_below_zero` | More was sold than bought before the ledger begins |
| `interest_included` | Split the payment into principal and interest |
| `source_changed`, `source_gone` | A source row changed after its link was confirmed, or it was removed |

### 6. Resuming after a crash

A resumed run and a new run must never be confused, so the difference is stored, not guessed:

- **A run writes all its stages to `run_stages` as `pending` before it starts.**
- **A run has a cutoff,** the time it began. Each stage uses only source rows that were loaded before it. A
  resumed run therefore works on the same rows as the first attempt.
- **The load time** is `completed_at` in `bookkeeper_tracker` for statement rows, joined by `statement_uuid`, and
  `ingested_at` for alerts. Eight tables that are loaded by hand have neither: `bonds`, `bond_transactions`,
  `metal_items`, `metal_purchases`, `loan_payments`, `retirement_transactions`, `share_plan_transactions` and
  `holding_changes`. The asset stage reads them in one transaction and
  corrects its entries in each run, so it needs no load time. The income stage reads the loan schedule in the same way.
- **A stage saves its results and its `done` mark together.** Both are saved or neither is, so a stage is never
  half done.
- **Starting the job always looks for an unfinished run first:**

| Last run | What happens |
|---|---|
| Completed | A new full run, with a new number and a new cutoff |
| Failed or crashed | The **same run number** continues at the first stage that is not done |
| Only open records, failed or crashed, and a full run is asked for | It is abandoned, and a new full run does its work too |
| Failed because source rows were missing | The same run number repeats every stage, so that `add_rows` can add them |
| Still running | Nothing. The second start stops. |
| Abandoned by a person | A new full run |

- Stages do not depend on this for safety. Each one also skips what the ledger already has.

### 7. The log

**`runs`**: one row for each run

| Field | Meaning |
|---|---|
| `run_id`, `kind` | The number, and `full` or `open records` |
| `started_by` | `schedule` or `person` |
| `state` | `running`, `failed`, `completed` or `abandoned` |
| `cutoff` | Source rows loaded after this time wait for the next run |
| `attempts`, `running_until` | How often it was started, and when a crashed run stops blocking others |
| `started_at`, `finished_at`, `code_version` | When, and with which code |
| `summary` | Counts from the last check |

**`run_stages`**: one row for each stage of a run

| Field | Meaning |
|---|---|
| `run_id`, `stage`, `position` | Which stage, and its place in the order |
| `output_table` | Where its records go |
| `state` | `pending`, `running`, `done` or `failed` |
| `records_read`, `added`, `changed`, `waiting`, `failed` | Counts |
| `attempts`, `started_at`, `finished_at` | How often, and how long |
| `reason_code` | Why it failed. Never a name, an amount or a description. |

### 8. One run at a time

- One run is expected, but AWS can send a scheduled event twice, and a person can start one during another.
- The log is the lock: the database allows only one run that is `running`.
- A crash cannot block the job for long. The mark ends 20 minutes after the last stage began.

### 9. Trying again

| Cause | What happens |
|---|---|
| Temporary, such as the database waking up | The stage is tried up to 3 times |
| A write that timed out | The stage first checks whether its `done` mark was saved |
| An error in the code or data | The run stops as `failed`. A person starts it again after the fix, and it resumes. |

It never tries until it succeeds. The same error would only repeat.

### 10. Records that fail or wait

**`open_records`** holds each record that a stage could not finish:

| Field | Meaning |
|---|---|
| `source_table`, `source_key`, `stage` | Which record, and where it stopped. Unique together. |
| `state` | `failed`, `waiting`, `solved` or `ignored` |
| `reason_code` | Such as `direction_unknown`, `category_changed`, `interest_unclear` or `payslip_missing` |
| `attempts`, `first_seen`, `last_tried` | Its history |

- **One bad record does not stop the others.** Every run tries the open ones again.
- An **open records** run uses the same stages on only these records. There is no second version of the code.
- A stage fails as a whole when more than 5% of its records fail, and at least 10. That points to a mistake in
  the code.
- While a record is `failed`, the report says that the totals are incomplete.
- **Two possible matches are not a failure.** They go to a person for review.

### 11. The code

One package, `personal_finance/ledger/`:

| Part | Its one job |
|---|---|
| `lambda_handler.py` | Reads the event and starts the runner |
| `runner.py` | Order of stages, resume, lock and log. It knows nothing about money. |
| `stages/` | One small class for each stage |
| `matching/` | Compares records and returns pairs. No database. |
| `assets/` | One reader for each kind of asset |
| `categories/` | Rules, direction and likely type. No database. |
| `storage/` | All SQL, and nothing else |
| `models.py` | The records that the parts exchange. They cannot be changed after they are made. |

How the design principles apply:

| Principle | In this code |
|---|---|
| **Single responsibility** | A stage decides, `storage` saves, and the runner orders. None does the work of another. |
| **Open for extension** | A new asset is a new reader in `assets/`, and a new stage is a new class in the list. The runner does not change. |
| **Substitution** | Every stage has the same form: `name`, `output_table` and `run(context)`, which returns counts. One shared test runs against each stage. |
| **Small interfaces** | A stage receives only the storage that it uses |
| **Dependencies passed in** | Stages receive their storage and clock, so tests use simple stand-ins and no AWS |

- Plain functions come before classes, and a pattern is used only where it removes repetition.
- The job has its own small Aurora client and uses no code of BookKeeper, so a change for one cannot break the other.
- Every stage is tested for: a normal run, a second run that adds nothing, a crash and a resume, one bad
  record, and a person's choice that stays.

### 12. Safety

- **For now the job uses the login of BookKeeper, which is the admin of the database.** The limits below apply when
  it gets its own login in a later phase. The code itself never deletes, and never writes to `source`.
- A new login, `ledger_writer`, reads `source` and writes only to `ledger`. It cannot delete, and it cannot change
  categories, rules, accounts, assets or dues. BookKeeper has no access to the ledger.
- A new table needs its own grant. Migration `0056` adds the one for `asset_entries`.
- A person's choice is never changed.
- Logs hold counts and reason codes only.
- Matches start as `suggested`. After a person has checked a sample of one kind, that kind can confirm itself.

### 13. Order of work

1. Migrations for `runs`, `run_stages`, `open_records` and the `ledger_writer` login.
2. The runner with its log, lock and resume, tested with invented stages.
3. Stages 1 to 3: rows with their alerts, a person's links and transfers.
4. Stages 6 to 9: rules, cash, deposits, likely type and checks.
5. **A trial on real rows, read-only, with nothing saved.** A person checks the result.
6. The stages for assets, income, loan and refunds, which are written. A second trial follows.
7. Commands to load and approve rules, and to link a payment to a person.
8. The Lambda, its deployment and its schedule, turned off.
9. **Opening amounts** on 1 April 2025, typed by a person. The transactions must then explain every printed
   balance.
10. The schedule is turned on.

**Later:** refunds of a part of a purchase.

### 14. What a person provides

- Approval of the rules, from a list with the matches of each one
- Cash in hand, deposits on 1 April 2025, and the names of people who owe or are owed money

### 15. Deploying and starting it

[One stack](../../infra/cfn/ledger-lambda.yml) holds the Lambda and its dependency layer. It
exists only on dev. The Lambda runs in the private subnets and reaches the Data API through the NAT instance, like
BookKeeper. Its schedule is in the [EventBridge stack](../../infra/cfn/eventbridge.yml), with the ones for email.
Alarms have a [stack of their own](../monitoring.md).

**The first time**, in this order:

1. Check that the NAT instance is running. Merge to `dev`, and check that the schema workflow applied `0052` and `0053`.
2. Run **Deploy Personal Finance Ledger Lambda**. It does not start the job.
3. Run **Deploy Personal Finance EventBridge** with the preview option off. It needs the ledger stack.
4. Run **Invoke Scheduled Event** with `LEDGER_CHECK`. Nothing is saved. Compare the counts in the log with the
   statements.
5. Send `LEDGER_RUN`, and then once more. The second run must add nothing.

| Event | What it does |
|---|---|
| `LEDGER_RUN` | Adds every new row, or continues a run that did not finish. The only one that may be `ENABLED`. |
| `LEDGER_CHECK` | The same, but saves nothing |
| `LEDGER_OPEN_RECORDS` | Tries only the records that failed or wait |
| `LEDGER_ABANDON` | Gives up a run that did not finish |

| Setting | Value | Why |
|---|---|---|
| Schedule | The 25th at 02:45 India time, on | Leaves 45 minutes for the scans and BookKeeper, which need about 10. Change it in [the schedule file](../../infra/params/email-discovery-schedules.json). |
| Time limit | 15 minutes | A run stays locked for 20, so a second one cannot start next to it |
| Waiting for Aurora | Up to 5 minutes | A paused database needs time to wake up. No run begins before it answers. With a stopped NAT instance the job also ends with `aurora_probe_unavailable`, but its log says `ConnectTimeoutError` instead of `DatabaseResumingException`. |
| Automatic retries | None | The job tries again itself when that can help. After that, a person looks first. |

### 16. Reading the logs

Each line in `/aws/lambda/personal-finance-dev-ledger` is JSON with an `event`. To follow a run, read these first:

| Event | Shows |
|---|---|
| `ledger_requested`, `database_ready` | What was asked for, and how long Aurora took to wake up |
| `ledger_run_started`, `ledger_run_resumed` | The run number, and how many stages were already done |
| `ledger_stage_started`, `ledger_stage_finished` | Each stage with its counts, its time and why records stay open |
| `ledger_stage_retried`, `ledger_stage_failed`, `ledger_start_failed` | The reason code and the line of code |
| `statement_failed` | Which table a failed query was for |
| `ledger_finished` | The counts of the whole run |

Each stage also explains its result, for example `alerts_compared` and `rules_applied`. `statement_done` shows the
time and the number of rows of every query. Logs never hold descriptions, amounts or source keys, and a test
checks this.

## Details that no statement gives

| Item | Why the ledger needs it | Plan |
|---|---|---|
| Loan schedule | The bank shows one payment. Only the principal reduces the loan, and only the interest is spending. | Load once into `loan_payments`. The loan is repaid. |
| Card purchases paid in instalments | One instalment holds principal, interest and tax | Check first whether the card statement prints the parts |
| Fixed deposits | The rate, maturity and purpose may not be printed. A renewal may leave no bank row. | Build from bank rows, and type what is missing |
| Splits and demergers | Units change without a purchase, and the cost must be divided | Typed by hand into `holding_changes` |
| Cost of older holdings | CDSL shows units without a cost | Opening row in `holding_changes` on 1 April 2025. Shares have one. Mutual funds do not, so their cost stays missing. |
| Fund orders before the first Coin report | CDSL may show the units without a price | Compare with CDSL, then type what is missing |
| Money lent to others | It is not spending until it is written off | Mark the bank row as a loan given, and link repayments to it |
| Cash withdrawn and spent | The bank shows only the withdrawal | The ledger adds the withdrawal to `cash_transactions`. A person types what was bought. |
| Life insurance with a cash value | The bank shows only the premium | Give premiums their own category from the start. The policy becomes an asset later. |

## Known gaps in the statements

- **Scapia card:** alerts only. Its PDF password changes every month, so the statements are not
  loaded. Spending on it is provisional and cannot be checked against a printed total. Fees,
  interest and refunds without an alert are missed. The bank payment is the only check.
- **Central Bank of India:** the account has no source for now. Money sent there is a transfer to an
  own account, not spending.
- **Months the bank never emailed:** they stay missing. The ledger marks the month as incomplete.

## Tables

First decide what each movement of money **is**. Only then give it a category.

| Type | Example | What it gets |
|---|---|---|
| **Self transfer** | Between own accounts, or a card bill payment | No category |
| **Investment** | Bank to broker, a mutual fund, PPF or a fixed deposit | An asset |
| **Redemption** | Money that comes back from an investment | The asset it leaves |
| **Withdrawal** | Cash taken from a bank account | Nothing yet. The cash is spent later. |
| **Deposit** | Cash paid into a bank account. Not a fixed deposit. | No category |
| **Transfer** | Money lent to or borrowed from other people | The person |
| **Income** | Salary, interest, dividends | An income category |
| **Expense** | Card purchase, UPI payment, rent | A spending category |
| **Loan repayment** | The principal part of an instalment | The loan it lowers |
| **Refund** | Money back on a card | The category of the purchase, which it lowers |
| **Other** | Decided, but no other type fits, such as a payment that failed and came back | No category |
| **Not sure** | No clear match or description | A likely type, and waits for a person |

- **Not every debit is an expense.** A card bill is a bank debit, but the spending happened when the
  card was used.
- **Not every card credit has a bank row.** Refunds and cashback do not come from the bank.

One payment can have parts of different types. A loan instalment has interest, which is an expense, and
principal, which is a loan repayment. It is split into parts that add up to the payment.

**Tables**, in a `ledger` schema:

| Table | Holds | Status |
|---|---|---|
| `categories` | Every type, category and sub-category | Written |
| `category_rules` | Patterns that map a description to a category | Written |
| `cash_transactions` | Cash withdrawn, deposited, spent and received | Written |
| `transactions` | Each bank, card, alert and cash transaction, with its category | Written |
| `decisions` | Every change of a category or a rule, with the old and new value. Rows are only added. | Written |
| `fixed_deposits` | Money put into fixed deposits, and what came back | Written |
| `accounts` | Own bank accounts and cards, with the balance on 1 April 2025 | Written |
| `assets` | Each thing that is owned, such as a fund, gold or PPF | Written |
| `asset_entries` | Each time that an asset goes up or down | Written |
| `dues` | Each person or loan that owes money or is owed money | Written |
| `links` | Which payment belongs to which card bill, transfer, asset or due | Written |
| `runs`, `run_stages` | [The log](#7-the-log) of the job | Written |
| `open_records` | [Records that failed or wait](#10-records-that-fail-or-wait) | Written |

Descriptions, rules, decisions, accounts, assets, dues and links are private. They stay in Aurora or in a private file, like the
bond rows, and never enter the repository.

### Payments and assets

Buying an asset has two sides. The **money** that was paid is in `transactions`. The **asset** that was
received is in `asset_entries`. A row in `links` joins them, so the event is counted once.

| Table | Question | Example |
|---|---|---|
| `assets` | What is owned? | Gold |
| `asset_entries` | When did it go up or down? | 5 grams more on a date |
| `links` | Which payment paid for it? | The payment to the jeweller |

There are three ways to pay for an asset:

| Paid from | Assets | How it is linked |
|---|---|---|
| Bank, card or cash | Funds, PPF, bonds, metals, fixed deposits, US deposits | To the payment. One purchase can have several payments, and one payment several purchases. |
| Salary or employer | EPF, NPS, employer shares | To the salary slip. No payment exists, so the entry says who paid. |
| Money already invested | Shares through the broker, US shares | The bank payment links to the deposit. Buying shares then turns that cash into shares. |

- Interest and growth inside EPF, PPF and NPS have no payment. They only raise the asset.
- `links` also joins two transactions: a card bill to its bank payment, and both sides of a transfer. Each
  link is suggested, confirmed or rejected, and says how it was found.
- Four source tables already have a `bank_record_id`: bonds, PPF, loan payments and US deposits. `links`
  starts from them.
- The value today also needs prices, which belong to the analytics layer.

### Receivables and liabilities

A **receivable** is money that others owe. A **liability** is money that is owed to others.

| Case | Where the balance comes from |
|---|---|
| Money lent, or a deposit paid | `dues`: what was given, less what came back |
| Money borrowed | `dues`: what was received, less what was repaid |
| Loan | `dues`, checked against `loan_payments` |
| Card bill | `accounts`: purchases and fees, less payments and refunds. A card has no row in `dues`. |

- **The balance is never typed.** Only the amount owed at the start is. Linked payments change it.
- Lending and getting money back are transfers. They are not spending or income. `analytics.v_breakdown` leaves out
  whatever is linked to a due, even if its category still says expense.
- **A shared bill has two parts:** the own share is an expense, and the rest is lent.
- **Money that is not returned stays pending,** and `v_dues` shows it as owed. It is not an expense, however
  long it takes. Only when a person gives up on it and marks it as written off, `v_written_off` finds
  the part that never came back, and the breakdown counts it as a miscellaneous expense in the month it was
  paid. An amount owed since before the ledger is not counted.
- **A loan instalment has parts too.** Only the principal is linked to the loan.
- **A payment is linked by its `transaction_id`.** Bank, card and cash rows all have one in `transactions`, so
  one person can have bank and cash payments together.
- The bank shows only a name, so a person marks the first payment as lent. Later links are suggested, and a
  person confirms them.

**Net worth** is the accounts, the cash in hand, the assets and the receivables, less the liabilities. It needs
prices, so it is calculated in the analytics layer.

### Fields

**`categories`**

| Field | Meaning |
|---|---|
| `category_id` | Primary key |
| `type` | One of the 11 types above. "Not sure" is a status, not a type. |
| `category`, `sub_category` | From the [category list](#category-list). Unique together with the type. |
| `needs_match` | Whether another side must be found |
| `is_active` | A category is retired, never deleted |

**`category_rules`**

| Field | Meaning |
|---|---|
| `rule_id` | Primary key |
| `pattern` | Regular expression, compared with letters only |
| `statement_type`, `direction` | Bank, card or cash, debit or credit. Empty means all. |
| `min_amount`, `max_amount` | Optional limits |
| `category_id` | Foreign key to `categories`. Empty means always ask. |
| `priority` | Which rule is tried first |
| `state` | `suggested`, `approved` or `retired` |

**`transactions`**

| Field | Meaning |
|---|---|
| `transaction_id` | Primary key |
| `source_record_id` | Foreign key to the statement row. Empty while only an alert exists. |
| `notification_id` | Foreign key to the alert. Empty when there was none. |
| `cash_id` | Foreign key to cash that was spent or received. Then the two fields above are empty. |
| `part_no`, `amount` | One part, or more when a bill or instalment is split. The parts equal the source amount. |
| `transaction_date`, `direction`, `currency` | From the statement, or from the alert until it arrives |
| `description` | The text that the category was based on |
| `category_id` | Foreign key to `categories`. A row that is not sure gets a [likely type](#when-no-rule-matches). |
| `status` | `not_sure`, `suggested` or `confirmed` |
| `decided_by` | `rule`, `match`, `person` or `automatic` |
| `rule_id` | Foreign key to the rule that was used |
| `reason` | Why it has this category, in words |
| `replaced_by` | The row that took over, when an alert and its statement row were saved apart. A replaced row is kept but never counted. |
| `note`, `updated_at` | A person's comment, and the last change |

**`cash_transactions`**

| Field | Meaning |
|---|---|
| `cash_id` | Primary key |
| `transaction_date`, `amount`, `description` | Typed by hand, or from the bank row |
| `kind` | `counted`, `withdrawal`, `deposit`, `spent` or `received` |
| `direction` | Follows from `kind` |
| `source_record_id`, `notification_id` | The bank row or alert of a withdrawal or deposit. Empty for the other kinds. |
| `note` | A person's comment |

- A row has a statement row, an alert, or both. A cash row has only `cash_id`. Each can be used once for
  each part.
- A linked source row cannot be deleted. `book_keeper.reconcile` deletes rows, so it must first handle
  the link.
- The list of all descriptions, with counts and dates, is a view.
- Triggers write `decisions`, so a change made by hand is recorded too. For a rule, every field is recorded.
- **To join two rows later,** set `replaced_by` on the row that goes, then give its source to the row that
  stays. Confirmed links must move first.
- An amount cannot be lower than the confirmed links that use it. When a statement corrects an amount, the
  job must report this and not skip it.
- The type of a category cannot change once it is used.
- The database does not check that the parts of a split add up. The `check` stage reports them as
  `parts_do_not_add_up`.
- **A withdrawal or deposit cannot be a part of a split yet,** because the cash and deposit lists hold the whole
  bank amount. It is reported as `split_not_supported`.
- **Cash can be counted twice** when an alert and its statement row were saved apart. The job reports
  `counted_twice` and does not join them. Delete the cash or deposit row of the alert, and the next run joins them.

### Fields of accounts, deposits, assets, dues and links

**`fixed_deposits`**: one list for each bank, like the cash list

| Field | Meaning |
|---|---|
| `fd_entry_id` | Primary key |
| `institution_code`, `transaction_date`, `amount` | The bank, the day and the amount |
| `kind` | `opening`, typed once for each bank, `placed` or `returned` |
| `for_emergency` | Whether the money is set aside for emergencies. Each bank has one total for each. |
| `interest_rate` | Percent a year, when it is known |
| `interest` | The part of a returned amount that is income. Typed by hand. Empty means unknown. |
| `estimated_interest` | The same part, estimated by the job. Used only while `interest` is empty. |
| `source_record_id`, `notification_id` | The bank row or alert. Empty only for `opening`. |
| `note` | A person's comment |

- **A fixed deposit is an investment.** Money that comes back is a redemption, and only its interest is income.
- The bank rows do not say which deposit was closed, so the table follows the total of each bank.
- Banks word a deposit differently. Some rows say sweep, and others only name the account that was funded.
- A row must agree with the bank row on the bank, the direction and the amount. Cash rows are checked too.
- While interest is unknown, the total in deposits is too low. The view marks it as not exact.
- **The job estimates the interest of SBI sweeps,** because the bank returns the deposit and its interest as one
  amount:
  1. If the amount is one earlier deposit, or what is left of it, with believable interest for the days it was
     held, the rest is interest.
  2. Otherwise the part above the last full 5,000 is interest. If that is more than 10% of the deposit, the part
     above the last full 1,000 is used, because older sweeps moved thousands.
  3. If that is not believable either, the row waits as `interest_unclear` until a person types the interest.
- **An estimate is never exact.** A deposit from before 1 April 2025 is not known, and tax may be deducted. The
  amount on the interest certificate of the bank belongs in `interest`, and wins.
- **`v_breakdown` counts this interest as income** and the rest as a redemption. In `v_transactions` the bank row
  stays one redemption with its whole amount.

**`accounts`**: one row for each own bank account and card

| Field | Meaning |
|---|---|
| `account_id` | Primary key |
| `name` | A short name. Unique. |
| `kind` | `bank` or `card` |
| `institution_code` | Joins the account to its transactions. Unique, and empty for an account without a source. |
| `opening_balance`, `opening_date` | The balance on 1 April 2025. For a card, what was owed. Empty means unknown, not zero. |
| `is_active`, `note` | A closed account is kept |

One `institution_code` is one account today. Card numbers that share a statement are one account.

**`assets`**: one row for each thing that is owned

| Field | Meaning |
|---|---|
| `asset_id` | Primary key |
| `name` | A short name. Unique. |
| `category_id` | Foreign key to an investment category, such as gold or large cap funds |
| `identifiers` | How the sources name it: ISIN, symbol, fund name or bond code. A name belongs to one asset only. |
| `unit` | `units`, `grams` or `money`. EPF, PPF, broker cash and US cash are counted in money. |
| `currency` | Rupees or dollars |
| `purpose` | Why it is held, such as growth or short term savings |
| `price_code` | The code that a price source uses |
| `expense_ratio` | Percent a year |
| `is_active`, `note` | A sold asset is kept |

Gold of a different purity is a different asset. Fixed deposits are in their own table. Futures and options are not assets. Their result is trading
income.

**`asset_entries`**: one row each time that an asset goes up or down

| Field | Meaning |
|---|---|
| `entry_id` | Primary key |
| `asset_id` | Foreign key to `assets` |
| `entry_date` | The date in the source |
| `kind` | `opening`, `buy`, `sell`, `deposit`, `withdrawal`, `interest`, `charge` or `change`, such as a split |
| `units` | Above zero when the asset goes up, below zero when it goes down |
| `amount` | What was paid or received, in the currency of the asset. Empty when it is unknown, such as for inherited gold. |
| `charges` | Stamp duty, brokerage and other costs, apart from the amount |
| `exchange_rate` | Rupees for one unit of a foreign currency |
| `paid_from` | `payment`, `salary`, `employer`, `invested cash` or `nothing`. Only `payment` needs a link. |
| `source_table`, `source_key`, `part_no` | The source row. Unique together, so nothing is added twice. Empty when it was typed by hand. |
| `note` | A person's comment |

The source tables have different keys, so the database cannot check `source_key`. The monthly job must check
that each source row still exists.

**`dues`**: one row for each person or loan

| Field | Meaning |
|---|---|
| `due_id` | Primary key |
| `name` | A short name. Unique. |
| `kind` | `lent`, `deposit paid`, `borrowed` or `loan`. The first two are receivables. |
| `opening_balance`, `opening_date` | What was owed at the start. Zero for a new one. |
| `status` | `pending`, `closed` or `written off` |
| `note` | A person's comment |

Its migration also adds the categories for a deposit paid and a deposit returned.

**`links`**: joins a payment to what it was for

| Field | Meaning |
|---|---|
| `link_id` | Primary key |
| `transaction_id` | Foreign key to the payment |
| `other_transaction_id`, `account_id`, `entry_id`, `due_id` | The other side. Exactly one is filled. |
| `amount` | How much of the payment this link uses |
| `status` | `suggested`, `confirmed` or `rejected` |
| `found_by`, `reason` | `match` or `person`, and why |
| `created_at`, `updated_at` | When it was added and last changed |

| Filled field | Used for |
|---|---|
| `other_transaction_id` | A card bill and its bank payment, both sides of a transfer, or a refund and its purchase |
| `account_id` | A transfer to an own account that has no statements |
| `entry_id` | A payment for an asset, or money from a sale |
| `due_id` | Money lent, returned, borrowed or repaid |

- One payment can have several links, and so can the other side. The confirmed links of a payment never add up
  to more than the payment.
- A rejected link is kept, so it is not suggested again. The same two sides are linked only once.

**Views**

| View | Shows |
|---|---|
| `v_bank_balances` | The balance that each bank and card printed last. Needs only the source rows. |
| `v_account_balances` | The balance of each account, next to the balance that the bank printed |
| `v_fixed_deposits` | The total in deposits after each row |
| `v_checks` | [What must always be true](#checks-that-must-always-pass), and what could not be checked |
| `v_dues` | What each person or loan still owes, or is owed |
| `v_written_off` | The part of each payment that a person has given up on |
| `v_due_payments` | The payments behind each due, with the bank, card or cash row of each one |

## Alerts and statements

An alert arrives first and is provisional. The statement arrives later and is final. **Both describe one
transaction, so they share one row.**

| Situation | `notification_id` | `source_record_id` | Counted as |
|---|---|---|---|
| Alert only | Yes | Empty | Provisional |
| Alert, then statement | Yes | Yes | Final, once |
| Statement only | Empty | Yes | Final |
| Alert missing from a statement that covers its date | Yes | Empty | Not counted. Goes to review. |

When the statement arrives, the row gets its `source_record_id`. The amount, date and description are
updated from the statement. **The category stays,** also when a person chose it.

**How an alert finds its row**

1. The same bank or card, currency, direction and amount.
2. The same reference number, when both have it. Different numbers do not reject a match, because one bank
   prints different numbers in its alerts and its statements.
3. The same day and the same name. A card alert shows only the first letters of a name.
4. The only candidate on the same day, and then the only one within 3 days.
5. Equal payments on one day can still be in doubt, such as two train fares. Each alert then takes any row of that
   day. All rows of the statement stay, so the totals are right either way.

One statement row takes only one alert, and a second alert for the same payment never takes the row of another
payment. In a read-only test on alerts since 1 April 2025, this paired about 94%.

**Suspected duplicates.** Some banks send two alerts for one payment. An alert gets an open record with the reason
`suspected_duplicate` when:

- its statement shows an equal payment within 3 days, but not this one, or
- another alert has the same reference, day and amount, or
- it has no details, and a standing instruction for the same amount was announced within 10 minutes. Each standing
  instruction explains one other alert, so a second payment still counts.

Until its statement arrives, a marked alert has the match state `review` and is left out of every total. So a
payment with two alerts counts once. Nothing is removed. Set the record to `ignored` when the payment is real, and the mark does not come back.

- **Provisional and final totals are shown apart.** A provisional amount never enters a final total.
- **Accounts with alerts only** stay provisional, such as the Scapia card.
- **An alert may never become final,** for example after a declined payment or a changed amount.
- The link is stored only in the ledger. `source` stays read-only for this job.

## Learning categories from descriptions

**Approve rules, not transactions.** One approved rule sorts every past and future transaction that it
matches.

### Rules table

`category_rules` holds one pattern for each payee or kind of shop:

| Column | Holds |
|---|---|
| Pattern | A regular expression, for example `SALON\|PARLOUR` |
| Applies to | Bank or card, debit or credit, and an amount range if needed |
| Category | Where a match goes, or `mixed` when one shop sells different things |
| Priority | A payee rule is tried before a general word such as "medical" |
| State | `suggested`, `approved` or `retired` |
| Results | How many rows it matched, and how many a person corrected |

- **Compare letters only.** Some banks split words in odd places, so spaces, digits and signs are removed
  before matching.
- **Two rules disagree:** a payee rule wins over a general word. Two rules of the same kind go to review.
- A view lists each cleaned description once, with its count and first and last date. It is where new
  rules come from. When the text has no name, it also shows the UPI address.
- Text that names no payee, such as a bare transfer reference, never gets a rule.
- **Short patterns are dangerous.** Without spaces, a few letters can match inside another word. Use at
  least five letters, or require a whole word, and show the matches before approval.

### Who decides

| Case | Result |
|---|---|
| A match with another account, card or order | Decided by the match. Descriptions are not used. |
| One approved rule | Categorised without asking |
| A suggested rule | Waits until the rule is approved once |
| `mixed`, or rules that disagree | Ask |
| Unknown, below a small amount | "Other expense", marked as automatic. It can be changed later. |
| Unknown, above that amount | Ask |
| Marked by a person | Never changed by the job |

The monthly report shows the total of automatic "other expense", so it cannot hide a growing cost.

### New rules

- After a run, suggest a rule for a payee that a person marked the same way twice, and for new descriptions
  that repeat. Show each one with its matches and total, for one yes or no.
- Ask about the few that are left, largest amount first.
- A rule that a person corrects twice returns to `suggested`.

**The first run** uses every stored description, including those before 1 April 2025. They add
knowledge, but only rows in scope enter the ledger.

## Category list

The names come from the expense, income and investment heads of the maintainer's spreadsheet, so that the
two can be compared. This list is the starting content of `categories`. The exact patterns are in a
private file, because they contain names.

**You choose** means that the statement does not say enough. A rule can still be added for a payee that
repeats.

### Totals

| Total | Adds up |
|---|---|
| Income | Every income category, before tax |
| Income in hand | Income received in the bank, after tax and deductions |
| Expenses | Every expense category, less refunds. It includes loan interest. |
| Loan repayment | Principal and extra repayments |
| **Total outgo** | Expenses and loan repayment |
| Net investment | Investments less redemptions |
| Not in any total | Withdrawals, deposits, transfers and self transfers. Other is shown apart. |

### Expenses

| Category | Sub-category | Recognised by |
|---|---|---|
| **Rent** | Rent | The word rent |
| **Insurance** | Term, health, motor | The name of the insurer |
| | APY | `APY` |
| | LIC | `LIC OF INDIA` |
| | PM policies | `PMJJBY`, `PMSBY` |
| **Bills** | Phone | Airtel, Jio |
| | Internet | The name of the provider |
| | Electricity | `ELECTRICITY`, BESCOM |
| | Petrol | `SERVICE STATION`, `PETROL` |
| | Bus and metro | Metro Rail, BMTC |
| | Entertainment | Netflix, Spotify, BookMyShow |
| | Maid, gas cylinder, water, cable TV, other | You choose |
| **Food: essential** | Ration | Supermarkets such as DMart, Smart Bazaar and BigBasket |
| | Vegetables | `VEGETABLE` |
| | Fruits | `FRUITS` |
| | Milk | Milk delivery, `NANDINI`, `DAIRY` |
| | Sweets | `SWEETS` |
| | Tea and coffee, drinks, ice cream | `CHAI`, `COFFEE`, `LASSI`, `JUICE`, `ICE CREAM` |
| | Dry fruits, snacks, flowers | You choose |
| **Food: outing** | Online orders | Zomato, Swiggy |
| | Eating out | `CAFE`, `RESTAURANT`, `TIFFIN`, `BHAVAN` |
| | Fast food | `PIZZA`, `BURGER`, `VADA PAV` |
| | Breakfast, tips | You choose |
| **Household** | Online shopping | Amazon, Flipkart. `mixed`, so always ask. |
| | Clothing | Myntra, Jockey, Lifestyle |
| | Salon | `SALON`, `UNISEX`, `PARLOUR` |
| | Household items, daily care, stationery, gadgets, other | You choose |
| **Obligations** | Taxi | Uber, Ola, Rapido |
| | Trains and buses | IRCTC, RedBus |
| | Flights | Airlines and travel sites |
| | Legal | The word legal in the payment note |
| | Taxes | `INCOMETAX`. Only tax paid from the bank, not tax taken from salary. |
| | Family support, hotel, challans, vehicle maintenance, repairs | You choose |
| **Medical** | Doctors | `HOSPITAL`, `CLINIC`, `NURSING HOME` |
| | Medicines | `MEDICALS`, `PHARMACY`, Jan Aushadhi |
| | Tests | `DIAGNOSTIC`, otherwise you choose |
| **Education** | Cloud services, subscriptions | Google Cloud, Google Play |
| | Other | You choose |
| **Donations** | Donations | Temples and shelters |
| **Loan cost** | Interest | `loan_payments` |
| | Fee | The amount that the bank takes on top of the schedule |
| **Miscellaneous** | Bank charges | Card and account fees with their GST |
| | Interest on other instalments | `INTEREST ON EMI` |
| | Post office, other | You choose |
| | Automatic other expense | Unknown payments below 500 rupees |
| | Cash not recorded | Cash that was withdrawn and spent without a note |

- **A shop decides the category, not the item.** A supermarket bill goes to ration, because the statement
  does not list what was bought. A person can split it.
- **Some names are merged.** Lunch, dinner and dining are eating out. Daily commute is bus and metro.

### Loan repayment

| Category | Sub-category | Comes from |
|---|---|---|
| **Loan** | Principal, extra repayment | `loan_payments`, linked to the bank row |

The spreadsheet counts the full instalment as an expense. Compare it with loan interest plus principal.

### Income

| Category | Sub-category | Comes from |
|---|---|---|
| **Salary** | Basic, house rent allowance, special allowance, conveyance, education, core, food, leave travel and other allowance | Salary slip |
| | Bonus, reimbursement, other | Salary slip |
| **Employer contributions** | Provident fund, pension (EPS), NPS, share plan | Salary slip. They never reach the bank. |
| **Bank interest** | Savings account. The transaction shows the bank. | `INTEREST CREDIT`, `INT PD`, `INTEREST PAID` |
| **Deposit and bond interest** | Fixed deposit | Bank rows of the deposit |
| | Gold bond | `SOVEREIGN GOLD` |
| | Corporate bond | The name of the issuer, matched to the expected amount |
| **Retirement interest** | EPF, PPF | `retirement_transactions`. No bank row. |
| **Dividends** | Indian shares | `ACHCR`, `DIVIDEND` |
| | US funds | `us_transactions` |
| | Employer shares | `share_plan_transactions` |
| **Trading** | Shares, intraday, futures and options | Broker statements. Charges are kept apart. |
| **Capital gains** | Funds, shares, bonds and deposits, gold | The sale less the cost. Missing when the cost is unknown. |
| **US account** | Cash interest, share lending | `us_transactions` |
| **Other** | Side work, other with tax deducted, other without | You choose |

**Taken from income before it arrives.** These explain the difference between income and income in hand:

| Category | Sub-category | Comes from |
|---|---|---|
| **Tax** | Income tax, professional tax | Salary slip |
| | Tax deducted on interest | Bond rows |
| | US dividend tax | `us_transactions` |
| **Other deductions** | Labour welfare fund | Salary slip |

The employee's provident fund and share plan amounts are also deducted, but they are investments.

- **Count each amount once.** The net salary in the bank equals the slip, and is not a second income. A
  slip can also list the employer's NPS as a deduction, or a dividend that the share plan already has.
- **Cashback is not income.** The spreadsheet lists card rewards as income. Here they are refunds, shown for
  each card.
- Short-term and long-term gains belong to the tax work in the analytics layer.

### Investments

**Paid from** shows whether to look for a bank row.

| Category | Sub-category | Paid from | Comes from |
|---|---|---|---|
| **Retirement** | EPF: employee | Salary | Salary slip |
| | EPF: employer, EPS | Employer | Salary slip |
| | NPS Tier 1 | Employer, or bank | NPS statements and salary slip |
| | NPS Tier 2 | Bank | NPS statements |
| | PPF | Bank | `retirement_transactions`, linked to the bank row |
| **Employer shares** | Employee, employer | Salary, employer | `share_plan_transactions` |
| **Equity funds** | Large cap, mid cap, small cap, flexi cap, tax saver | Bank | Coin reports, checked by CDSL |
| **Debt and savings funds** | Arbitrage, liquid and short term, equity savings, income | Bank | Coin reports, checked by CDSL |
| **Shares and ETFs** | Shares, index ETF, liquid ETF | Broker cash | Contract notes, checked by CDSL |
| **Bonds** | Gold bonds, corporate bonds | Bank or broker cash | `bond_transactions` |
| **Fixed deposits** | Emergency, other | Bank | `SWEEP`, `STDR` |
| **Gold and silver** | Physical gold, physical silver | Bank or card | `metal_purchases`, linked to the jeweller's payment |
| | Gold and silver ETF | Broker cash | Contract notes |
| **US investments** | Share ETFs, crypto ETFs | US cash | `us_transactions` |
| **Cash held for investing** | Broker cash | Bank | `ZERODHA` rows and the broker ledger |
| | US cash | Bank | The deposits in `us_transactions` |

- Funding a broker is the investment. Buying with broker cash only moves it, so it is not counted twice.
- **A redemption is not income.** It has the same categories as the investment. Matching splits the amount
  into the cost, which is the redemption, and the gain, which is income.
- Brokerage, stamp duty and other charges are kept apart from the amount invested.
- Interest and growth inside EPF, PPF and NPS are not new investment.
- The fund itself is the asset. The sub-category comes from the asset, not from the bank text.

### When no rule matches

Matching runs first, so transfers between own accounts are already gone. Each row that is left gets a likely
type, and its status stays `not_sure` until a person or a new rule decides:

| Row | Likely type | Sub-category |
|---|---|---|
| Any debit below 500 rupees | Expense | Automatic other expense. Its status is `suggested`. |
| Card debit of 500 or more | Expense | Not sure |
| Bank debit from 500 to below 5,000 | Expense | Not sure |
| Bank debit of 5,000 or more | Other | Money out. It is often a transfer, an investment or a loan. |
| Card credit | Refund | Not sure |
| Bank credit | Other | Money in. It is often a transfer or a refund, so it is not counted as income. |

Income and investment also have a "Not sure" sub-category, for when a person knows only the type.

### Until matching splits them

The bank shows some amounts as one row. These hold the row until matching replaces it with its parts:

| Type | Category | Sub-category |
|---|---|---|
| Income | Salary | Net pay, to be split |
| Investment and redemption | Funds | To be matched |
| Loan repayment | Loan | Instalment, to be split |

Tax and other deductions come only from the salary slip. Their categories are added with that step.

### Cash

`cash_transactions` is one list of all cash, and the view `v_cash` shows the **cash in hand** after each row.

| Kind | Effect | Added by |
|---|---|---|
| Counted | The start | A person, once |
| Withdrawal | More cash | The ledger, from the bank row |
| Deposit | Less cash | The ledger, from the bank row |
| Spent | Less cash | A person |
| Received | More cash | A person |

- **A withdrawal is not an expense.** The expense is what the cash bought. Counting both would double it.
- Cash that is spent or received also enters `transactions`, where it gets a category like any other row.
  Withdrawals and deposits are there already, as bank rows.
- **A person cannot type a withdrawal or a deposit.** The database refuses it, because the bank row would add
  it again.
- An alert can add a withdrawal before its statement arrives. The statement then completes the same row.
- Withdrawals appear only when the ledger runs, so the cash in hand can look too low until then.
- When a new count is lower than the cash in hand, type the difference as "Cash not recorded".

### Transfers, cash and refunds

| Type | Category | Recognised by |
|---|---|---|
| **Self transfer** | Own account | Both sides match, or the holder's own name |
| | Card payment | The card shows the same payment |
| **Withdrawal** | ATM, cheque or branch | `ATM`, `CASH WITHDRAWAL` |
| **Deposit** | Machine or branch | `CASH DEP` |
| **Transfer** | Money lent, money borrowed | You choose |
| **Other** | Reversed payment | The same amount returned by the same payee |
| | Not classified: money in, money out | You choose |
| **Refund** | Purchase refund | The shop's name on a card credit |
| | Cashback, reward | `CASHBACK`, `REWARD` |
| | Fuel surcharge returned | `FUEL TRXN` |

## Rules

### Evidence

1. **Never change a source row.** The ledger points to it by `source_record_id`, not by
   `transaction_hash`, which can repeat. A row without that ID, such as a salary slip or a fund
   order, is identified by its statement and `source_row_locator`.
2. **Use only `COMPLETED` statements for final totals.** Alerts stay provisional. They never enter a
   final total, and Scapia is reported apart until it has another source.
3. **Use each row once.** One row can be split between lines, but the parts must equal it.
4. **Count an overlap once.** Two statements of one account can print the same row. Equal rows inside
   one statement are real and are both kept.
5. **Lose nothing.** Every row in scope is posted, linked as an overlap, or waiting for review. The
   three counts must equal the source count.

### Matching

6. **Suggest, then confirm.** Start from the rules that match bond interest to bank rows. A rule can
   confirm its own matches only after a person has checked a sample and found no mistakes.
7. **Look for a match in this order:** the same reference number, then the same amount, the opposite
   direction and a close date. Similar text alone is never enough.
8. **One candidate only.** With two or more, leave the row for review. One bank row may match several
   card payments, if only one set of payments adds up to it exactly.
9. **Amounts must be equal.** A rule that allows a difference must say how much and why, and the
   difference gets its own line, such as a fee or tax.
10. **Remember decisions.** A confirmed or rejected match survives a rebuild. A correction adds a new
    decision with a reason and keeps the old one.

Date limits to start with. Check them in the data tests before using them:

| Match | Days apart |
|---|---|
| Between own bank accounts | 3 |
| Bank to card | 5 |
| Bank to broker or US account | 5 |
| Net pay to salary credit | 10, from the end of the month |
| Bank to PPF | 10, as in the current review query |
| Refund to purchase | 180, after the purchase |

### What each event means

| Event | Rule |
|---|---|
| **Own transfer** | Never income or spending. If the other side has no statement, post it to that account and mark it unverified. |
| **Card purchase** | Spending on the purchase date, not on the date of the bill |
| **Card payment** | A transfer to the card. A bill paid in parts stays as separate payments. |
| **Refund or reversal** | Lowers the category of the purchase. Without a purchase it still lowers spending. It is never income. |
| **Fees, interest and GST** | Their own categories, never part of the purchase |
| **Salary** | The bank credit must equal the net pay on the payslip. The other lines stay in the payslip rows. |
| **Employer contributions** | An asset entry, paid by the employer. They never reach the bank, so they are not in `transactions`. A report on income reads them from the payslip. |
| **Broker funding** | An investment, held as broker cash. Buying shares only turns that cash into shares. |
| **Share and fund orders** | Take the units from one source for each asset, and use CDSL only as a check. Charges get their own line. |
| **Dividends and interest** | Income before tax. Tax deducted is a separate line, and the bank credit is what is left. |
| **NPS, EPF and PPF** | A deposit is an investment. Interest or growth inside the account has no bank row. |
| **Fixed deposit** | Opening it is an investment. At maturity, the principal returns to the bank and only the interest is income. |
| **Loan** | The instalment is an outgo. Its interest is an expense and its principal is a repayment, which is not spending. A fixed amount that the bank takes on top of the schedule is a fee until it is explained. |
| **Money lent** | A transfer to that person. A repayment lowers what they owe. It is spending only when written off. |
| **Cash** | A withdrawal moves money to `cash_transactions`. Cash spending is typed by hand, and the rest stays as cash in hand. |
| **Foreign currency** | Keep the original amount, the currency and the rate. Never add up amounts in different currencies. |
| **Splits and demergers** | Move units and cost only. They create no income. |

### Categories, dates and missing data

11. **Never guess a category.** Only an approved rule or a person decides one. Small unknown payments go
    to "other expense" and are marked as automatic. Everything else stays "not sure".
12. **A person's choice always wins.** The monthly run never changes a transaction that a person has
    marked. Only a person can change it, and the old choice is kept.
13. **Use the transaction date.** The financial year runs from April to March.
14. **Missing is not zero.** Show an unknown cost, price or balance as missing.
15. **Mark incomplete months.** Each account and month is complete, incomplete or unused. A total that
    includes an incomplete month says so.
16. **Use `Decimal` and `numeric`,** without rounding.
17. **Open every account on 1 April 2025** with the printed balance. Opening balances are not income.

## Checks that must always pass

`ledger.v_checks` has one row for each thing that was checked. **`NOT CHECKED` means that there was nothing to
compare,** and is never a good result.

| Check | Looks at | Not checked while |
|---|---|---|
| `account balance` | The ledger against the last printed balance of each bank and card | The account has no row or opening balance in `accounts`, or the bank prints no balance |
| `cash in hand` | Cash that is below zero | Cash was never counted |
| `money owed` | A due below zero, or closed with something left | |
| `loan schedule` | The balance after each instalment | It is the first instalment that is known |
| `both sides of a transfer` | A transfer that only a rule recognised | |

The log shows the counts in `checks_compared`. The parts of a split are checked by the job, and the units of assets
by `fill_assets`. `quality.v_source_checks` compares payslips and card payments with the bank.

The whole list:

| Check | Compares |
|---|---|
| Parts | The parts of a split add up to the source amount |
| Links | The payments linked to a card bill or an asset add up to it, or the difference has a reason |
| Cash | The cash in hand agrees with a count, and is never below zero after all withdrawals are in |
| Rows | Posted, overlapping and "not sure" rows equal the source rows |
| Card payments | Every card payment has a bank row, or is listed with the reason |
| Bank | The ledger balance equals the printed balance on each statement date |
| Card | Purchases, fees, refunds and payments explain the change in what is owed, where the statement prints it |
| Transfers | No confirmed transfer has only one side, apart from accounts without a source |
| Salary | Gross pay less deductions equals net pay and the bank credit |
| Loan | The balance equals `loan_payments` |
| Dues | No pending due is below zero, and a closed one is zero |
| Holdings | Units equal the CDSL, NPS and Vested units on the same date |

## Compared with the spreadsheet

The ledger decides what each transaction means and what it is linked to. The views that look like the sheets
belong to the `analytics` schema and only read. The first ones are written, and the rest follow the ledger.

| Sheet | View | Still needed |
|---|---|---|
| Asset info | `analytics.v_holdings` | The Lambda, the older orders and the opening positions. Prices come later. |
| Investment transactions | `analytics.v_investment_transactions` | The Lambda, and the older orders that only the sheet has |
| Metals and metal items | `source.metal_purchases`, `source.v_metal_items` | Nothing |
| Employer shares | `source.share_plan_transactions` | Nothing |
| Retirement | `source.retirement_transactions` and the NPS views | Nothing |
| Fixed deposits | `ledger.v_fixed_deposits` | The Lambda, the opening amount and the interest |
| Loan | `source.v_loan_payments` | Nothing |
| Receivables and liabilities | `ledger.v_dues`, `ledger.v_due_payments` | The Lambda, and the names |
| Expenses by year and month | `analytics.v_breakdown` | The Lambda and the approved rules |

The dashboard, prices and planned amounts for later months come after the ledger, in the analytics layer.

The ledger is ready when every check passes for the period, and one month agrees with the
maintainer's spreadsheet or each difference is explained.

## Decisions to make

| Question | Suggestion |
|---|---|
| How are matches confirmed? | A review query and a private command, as with bond interest |
| Who approves the first rules? | The maintainer, once, from a list with the matches of each rule |
| Which unknown payments are small? | Below 500 rupees. Larger ones are asked about. |
| Is cashback income? | No. It lowers spending. |
| How are card instalments split? | Check first what the card statement prints |
| How does BookKeeper stay unable to change the ledger? | A separate database role for the ledger |
