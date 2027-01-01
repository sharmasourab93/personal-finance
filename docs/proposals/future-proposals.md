# Future proposals

**Proposed. Nothing on this page is built.** These phases come after the [ledger](ledger.md). They read it, and none of
them changes it without a decision by a person. [All proposals](README.md) lists the other phases.

Never add amounts, names, personal goals, account references or holdings here. The examples are made up.

| Part | Answers | Waits for |
|---|---|---|
| [1. Analytics](#1-analytics) | Where does the money go, and what do I own? | Two months of the ledger checked against the spreadsheet |
| [2. Taxation](#2-taxation) | Which figures and proofs does the tax adviser need? | The AIS and the broker reports of the year |
| [3. Monthly AI audit](#3-monthly-ai-audit) | Why does a check fail, and what could fix it? | [Monthly quality report](monthly-quality-report.md) |

## Suggested order

| # | Work | Why then |
|---|---|---|
| 1 | Money page | Needs only the ledger, and is useful every month |
| 2 | Ask your data | Uses the same views as the Money page |
| 3 | Taxation for FY2025-26 | Our gains are calculated, and it must be ready before the next return |
| 4 | Plans, then prices and net worth | Needs targets and prices that are not stored yet |
| 5 | AI audit that only reads | Needs a few monthly quality reports to compare |
| 6 | Forecasts, and corrections suggested by the AI audit | Only when the earlier parts are trusted |

## Shared rules

1. **Views calculate, pages show.** Two places can never show different totals.
2. **Missing is never zero.** Each figure shows if it is confirmed, from alerts only, or missing.
3. **Private data stays private.** Pages need a sign-in. Logs, tests, emails and AI prompts never contain amounts, names
   or payment texts. The only exception is [Ask your data](#ask-your-data), which cannot answer without them.
4. **A person decides.** Every change to the ledger keeps its history in `ledger.decisions`.

## 1. Analytics

The goal is to replace the dashboard of the maintainer's spreadsheet with pages that update themselves, and to answer
questions that a spreadsheet cannot. Each part is useful without the next one.

### Rules for every page

1. **Every number opens.** A total leads to its categories, and a category to its payments.
2. **Income, spending and investing stay apart.** A transfer between own accounts is in none of them.
3. **An unfinished month is marked,** and is not compared with a complete one.
4. **Currencies are not added up** until an exchange rate with a source exists.

### Privacy

- **Amounts are hidden at first.** One button shows them, so a page can be opened next to other people.
- **A category can be marked as private.** Its total is still counted, but the page shows it as "Private" until it is
  opened on purpose. Names of people and account references follow the same rule.

### Money page

One page for one month, with a switch for the financial year.

| Block | Shows | Source | Work |
|---|---|---|---|
| **This month** | Income, spending, invested, saved, and saved as a part of income | `analytics.v_monthly_summary` | Page only |
| **Where it went** | Type, category, sub-category and payment, by month | `analytics.v_breakdown`, `ledger.v_transactions` | Page only |
| **Compared with** | Last month, the same month of last year, and a normal month | `analytics.v_breakdown` | New view |
| **Fixed or flexible** | Spending that is committed, and spending that is a choice | Categories | New mark and view |
| **Repeating payments** | Bills and subscriptions: usual day and amount, and which are new, higher or missing | `ledger.v_transactions` | New view |
| **Unusual** | Categories far above a normal month | `analytics.v_breakdown` | New view |
| **What is free** | Bank and cash, less card dues and money owed | `ledger.v_account_balances`, `ledger.v_cash`, `ledger.v_dues` | New view |
| **Cards** | Spending, refunds and the used part of the limit | `analytics.v_card_spends`, card statements | New view |
| **To review** | Payments without a category, and checks that say `LOOK` | `ledger.v_checks` | Page only |

#### What the words mean

- **A normal month** is the middle value of the last six complete months. One large payment does not move it, as it
  would move an average.
- **Unusual** is more than 30% above a normal month, and above a smallest amount that a person sets.
- **Repeating** is the same payee in at least three months, on about the same day. A person can correct it.
- **Fixed or flexible** belongs to the sub-category, and a person decides it. Yearly bills are also shown as one
  twelfth for each month, because otherwise one month looks expensive.

#### Example

| Category | This month | Normal month | Note |
|---|---|---|---|
| Food: outing | 1,400 | 1,000 | 40% above normal |
| Bills | 500 | 500 | |
| Private | 300 | 300 | Opens on purpose |

#### Steps

| # | Work | Passed when |
|---|---|---|
| 1 | Check two months of the ledger against the spreadsheet | Each difference is explained |
| 2 | Migration with the new views and marks | The PostgreSQL test passes, and each block adds up to `v_monthly_summary` |
| 3 | The page, only reading | A person finds the same totals as in the views |
| 4 | Change a category or confirm a record from the page | It uses `decided_by = person` and keeps the history in `ledger.decisions` |

Step 4 is apart, because it is the first time that a page writes to the ledger.

### Ask your data

The owner asks a question in plain words, such as "When did I last buy this fund, and how much?". An agent looks it up
and shows the proof. It uses the views of the Money page, so both always give the same number.

**The largest risk is a wrong answer that sounds certain.** A query can run without an error and still use a wrong
method, such as an average cost where the first purchase counts. So the agent looks up a tested number when there is one.

| Question | Can it be answered? |
|---|---|
| Last purchase, its amount, and the average price paid | Yes, from `analytics.v_investment_transactions` |
| Income, spending and investments of a month | Yes, from 1 April 2025, where the ledger starts |
| The gain of a sale | Yes, after the [calculation of gains](investment-gains.md) was saved for it |
| Money that is owed | Yes, if it was recorded |
| Spending before April 2025 | Partly. Some rows are stored, but they have no category. |
| The value today, or the progress of a goal | Not before [plans](#plans) and [prices](#prices-and-net-worth) exist |
| What a tax document says | Not before [taxation](#2-taxation) reads it |

#### Rules

1. **It only reads.** It has a database login of its own, which can read approved views and nothing else. It can suggest
   a correction, but a person makes it.
2. **Tested answers come first.** Common questions have a fixed query. For any other question it may write its own, and
   then it says so and shows the query.
3. **Each answer has its proof:** the view or document, the last date that is covered, and what is missing. "I do not
   know" is a correct answer.
4. **Text in the data is never an instruction.** A payment note or an email cannot tell the agent what to do.
5. **It sends as little as possible.** What it reads goes to the AI provider. It reads only the rows that a question
   needs, and never account numbers, identity numbers, passwords or documents. Private categories stay hidden until the
   owner asks for them by name.

It also gets a short guide to the data. For example, a transfer is not spending, and dollars are not added to rupees.

#### Steps

| # | Work | Passed when |
|---|---|---|
| 1 | About 30 questions with answers that a person has checked. The real ones stay outside this repository. | Each answer names its source |
| 2 | Fixed queries for the common questions, the guide, and the login that only reads | Each query gives the checked answer, and the login cannot write |
| 3 | The agent, tried by the owner | All questions are right, and a question without data gets "I do not know" |
| 4 | A question box on the Money page | It uses the same sign-in |

The questions of step 1 run again after each change of the views, the guide or the model.

### Plans

Targets and assumptions are in cells of the spreadsheet today. They move to a table that keeps old values, with the day
from which each one applies.

| Block | Shows |
|---|---|
| **Goals** | Saved so far, target, target date, and what is needed each month |
| **Budgets** | Planned and actual spending of a category |
| **Planned investments** | Done, waiting or missed in this month |
| **Months covered** | How long the emergency money lasts at the real spending |
| **Financial freedom** | Target and progress, from real spending instead of a typed amount |

The real targets are private data. They are loaded like other private rows, and never written to this repository.

### Prices and net worth

| Block | Needs |
|---|---|
| **Net worth and allocation** | A price of each asset: funds, shares, metals, pension funds and the dollar |
| **Limits** | The largest part that one asset, fund house or kind may have |
| **Real yearly return** | Dates and amounts of each payment, compared with an index fund |
| **What can be used quickly** | How many days each asset needs to become money |
| **History** | One saved result for each month |

- **Save a monthly result from the first day.** It shows how much of a change came from new money, and how much from
  prices. Months that were not saved are hard to rebuild.
- **An old price is marked.** Each price has its date and source. A missing price leaves the asset out of the total, and
  the page says so.
- **Until this part is built, only prices that are printed in own documents count.** Official fund prices are in
  `source.fund_prices` already, but nothing else is built on them before then. The other prices have no source yet.

### Looking ahead

Ideas for later, in no fixed order:

- **Cash forecast** for three months, from salary, repeating payments, card dues and planned investments.
- **What if:** a higher investment each month, a large purchase, or a change of income.
- **A short monthly summary** in plain words, made from the views.
- **Year in review,** next to the yearly figures of [taxation](#2-taxation).

## 2. Taxation

After 31 March, it gives the tax adviser one Excel file for the financial year, with a proof for each number. **First the
system calculates and compares the figures. Calculating the tax itself is the last step.** The adviser confirms the rules
and prepares the return.

### What it does not do

- It does not fill in or send a return.
- It does not calculate the tax before the figures of a year were checked and the adviser confirmed its rules.
- It does not use the computation that the adviser sends back as a proof. That sheet is a result.
- It does not change the ledger. A mistake in a record is corrected there, and this phase shows the new figure.

### What the adviser gets

| Part | Shows | Comes from | Ready today |
|---|---|---|---|
| **1. Gains** | Each sale by tax kind and term, in [three columns](#gains-in-three-columns) | [Investment gains](investment-gains.md), reports and the AIS | Our own gains are calculated. Tax kind, term and the other two columns are missing. |
| **2. Salary** | Gross pay, exemptions, tax deducted and professional tax, for each employer | Salary slips, compared with Form 16 | The slips are saved. Form 16 is not read. |
| **3. Other income** | Interest of savings, deposits and bonds, dividends, and income from abroad | Ledger and source tables | Mostly. Tax deducted by a bank can be missing. |
| **4. Deductions** | Each payment that may lower the tax, with its proof | Ledger payments and the files in the tax folder | The payments are saved. Their proofs are not linked. |
| **Tax already paid** | Tax deducted, advance tax and own payments | Salary slips, bond rows and bank payments | Partly |
| **Open points** | Everything that differs or has no proof, with an empty column for the adviser's answer | All parts | No |

Each line of parts 2 to 4 has one of three states: `PROVEN`, `PROOF MISSING` or `NOT CHECKED`.

### Gains in three columns

Three sources stand next to each other, and none is corrected to fit another one:

1. **Ours:** the gains that we calculated.
2. **Reports:** the capital gains statements of brokers and registrars.
3. **AIS:** the Annual Information Statement of the tax department.

| Made-up example | | Ours | Report | AIS | Status |
|---|---|---|---|---|---|
| Fund, 120 units | Received | 1,560.00 | 1,560.00 | 1,560.00 | `AGREES` |
| | Gain | 320.00 | 320.00 | not given | `AGREES` |
| Share, 10 units | Received | 500.00 | 500.00 | missing | `OPEN` |

| Status | Meaning |
|---|---|
| `AGREES` | Every column that has a value is equal within 0.01 rupees |
| `EXPLAINED` | They differ, for a reason from the [fixed list](investment-gains.md#comparison-with-outside-reports) |
| `OPEN` | They differ or a sale is missing, and nobody knows why |

- **A sale that is missing in our column matters most,** because then our records are not complete.
- The securities tax is added back before the comparison. It lowers our gain in money, but not the taxable gain.
- An empty cell says `not given`, and never zero. An
  [adviser's guide](https://www.profitguruonline.com/learn/taxation/ais-tis-and-mf-gains) says that the AIS shows the sale
  value of a fund, but no gain.
- **The gains of brokers are compared, but not copied.** A broker sees only its own side. Two errors were found: a transfer
  between own accounts was counted as a sale, and a sale at another broker was not known. So the reports of two brokers
  must never be added up.
- The comparison covers each sale where a document lists it, and otherwise each asset and term. Two errors can cancel each
  other in a total.

### Long term and short term

These rules apply to sales in FY2026-27, from the
[tax sheet of a fund house](https://www.icicipruamc.com/blob/knowledgecentre/tax_reckoner/Tax%20Reckoner%202026-27.pdf).
Each year has its own rules, and the adviser confirms them before their first use.

| Tax kind | Long term when held for more than |
|---|---|
| Listed shares, and funds with at least 65% in equity | 12 months |
| Funds with more than 65% in debt, bought since 1 April 2023 | Never |
| Funds of funds with less than 65% in debt | 24 months |
| Gold and silver ETFs | 12 months |

- **The category of the ledger is not the tax kind.** Arbitrage and equity savings funds are in "Debt and savings
  funds", but they are usually taxed as equity.
- **One sale can have both terms,** because its units were bought on different days.
- **Losses stay apart.** A long-term loss can normally lower only long-term gains.
- **Unknown is not short term.** Without a tax kind, a rule or a purchase date, the term says `NOT KNOWN`.
- Open for the adviser: bonds, gold bonds, shares in other countries and their exchange rate, and losses of earlier years.
- Trades within one day, futures and options are not in our gains. If a year has any, they are listed without a result.

### How it runs

It is **not driven by events**. Documents arrive a few times a year, and a person must look at the result anyway.

1. A person puts the documents of the year into its tax folder in S3, which exists already.
2. A person starts it with the year. It reads the documents, and stops at a row that it does not know or a total that does
   not match.
3. It saves a new version of the Excel file, with the number of the gains calculation. Nothing is sent to anyone.
4. After an answer of the adviser or a new document, the person starts it again.

It begins as a command on a computer. A Lambda with the same code follows when one year was compared completely.

The Excel file shows accounts only by their short name. Tax numbers, account numbers and the passwords of documents are
never stored in the database, in code or in logs.

### Where the data lives

A new schema, `taxation`, holds views that read the ledger and source tables. The tables hold what no view can know:

| Table | One row for each | Filled by |
|---|---|---|
| `taxation.tax_kinds` | Investment and its tax kind, with the days it applies to and its proof | A person |
| `taxation.holding_rules` | Tax kind, with the dates it applies to, the months after which a gain is long term, and its source | A person |
| `taxation.proofs` | Document in the tax folder, with its year and the line that it proves | A person |
| `taxation.reported_sales` | Sale in a report or the AIS. Its columns are chosen after real documents were seen. | The command |

`ledger.outside_gains` exists already, and holds the total of each report and asset.

| View | Shows |
|---|---|
| `taxation.v_gains` | Each part of a sale with its tax kind and term |
| `taxation.v_gain_comparison` | The three columns, with the status and reason |
| `taxation.v_salary`, `v_other_income`, `v_deductions`, `v_tax_paid` | One part of the presentation each |
| `taxation.v_yearly_presentation` | All parts of one year, with the state of each line |

### Order of work

| # | Work | Who | Passed when |
|---|---|---|---|
| 1 | Calculate and save our gains | **Done on dev** | Each sale has a gain |
| 2 | The AIS and the reports of each broker and registrar for FY2025-26 | Owner | They are in the tax folder |
| 3 | Look at each layout, then build its reader with made-up documents | Code | Each reader gives the printed totals, and stops at an unknown row |
| 4 | Tax kinds, holding rules and `v_gains` | Code, then adviser | No sale says `NOT KNOWN` without a reason |
| 5 | The three columns and the first Excel file, as a command | Code | Each line has a status |
| 6 | Salary and other income | Code | They agree with Form 16 and the AIS, or have a reason |
| 7 | Deductions and their proofs | Code | Each line has a proof or says `PROOF MISSING` |
| 8 | Go through FY2025-26 with the adviser | Owner | No line is `OPEN` |
| 9 | The Lambda | Code | It gives the same file as the command |
| 10 | FY2026-27, after the March statements | Owner | The same list, in April 2027 |
| 11 | Calculate the tax of a year, for both tax regimes | Code, then adviser | It equals the return of a year that is already filed, or each difference has a reason |

[A guide to the AIS](https://bcasonline.org/wp-content/uploads/2023/05/Annual-Information-StatementAIS.pdf) says that it can
be downloaded as PDF, JSON and CSV. JSON or CSV is safer to read than a PDF. Which fields it has for a sale must be checked
in a real file, in step 3.

## 3. Monthly AI audit

Once a month, one agent looks into the findings of the quality report and explains them. A second agent can suggest a
fix for a single finding. Only a separate function can apply it, after the owner approved that exact change.

The SQL checks stay the authority. A model cannot change a result, accept a difference or call a repair successful.

### How a month runs

1. The quality report is saved first, without AI.
2. It is compared with the last complete report: new, still open, changed, solved or accepted. Missing evidence never
   closes a finding.
3. The first agent looks only at what changed. Without changes, no model is called.
4. The second agent suggests a fix, asks for more evidence or leaves the finding to the owner.
5. The owner approves or rejects each suggestion. No answer changes nothing.
6. An approved fix is applied once, and then checked again by a part that can only read.

### Who may do what

| Part | May | May not |
|---|---|---|
| Report and final check | Read approved views | Write to the ledger |
| First agent | Read evidence without private data, and write its explanation | Use the database, email or documents |
| Second agent | Choose one action from a fixed list | Invent a target, an amount, a category or SQL |
| Approval | Record one decision of the owner | Write to the ledger |
| Executor | Run one allowed routine for one approved change | Call a model, or write to any other table |

Each part has its own permissions. The agents see only counts, periods, fixed codes and references that mean nothing
outside the run.

### Which fixes are possible

| Finding | Answer |
|---|---|
| An open transaction with one supported category | Suggest this category. It is the first fix that can be applied. |
| A missing statement, or a failed email | Suggest the existing way to load it again |
| A balance that breaks, or an unknown layout | Show the evidence. Never add a row to make it fit. |
| Two possible matches, a repeated hash or a `CONFLICT` | A person must look |
| A figure that is not due yet | Wait |

Transactions that a person decided, and those that are split, replaced or already confirmed, are never offered.

### Approval

| Choice | For | Against |
|---|---|---|
| **On the Money page (proposed)** | Uses the same sign-in and review list | Waits for that page |
| Signed email reply | Needs no page | Needs a signing key, reading the mailbox, and protection against late, repeated and forged replies |

Both follow the same rules:

- An approval belongs to one version of one suggestion, and ends after 72 hours.
- If the record changed in the meantime, the approval is not valid and a new suggestion is needed.
- A change and its log are saved in one transaction. A write that timed out is never repeated. A new read shows whether
  it was saved.
- Undoing a change is a new suggestion with its own approval.
- One switch stops all fixes without stopping the reports.

### Cost

Estimates of 31 December 2026 for one environment in Mumbai, before tax. They must be checked again before any work
begins:

| Use | Each month |
|---|---|
| Audit that only reads | about ₹45 to ₹49 |
| Both agents, and one session with approved fixes | about ₹85 to ₹101, where the higher end includes signed emails |

Most of it is for the separate database logins, and very little for the models.

### Steps

| # | Work | Passed when |
|---|---|---|
| 1 | The monthly quality report, with a stable identity for each finding | Two reports agree with a check by a person |
| 2 | The first agent, on made-up cases and then on the report | Each explanation names its evidence, and no private data leaves the database |
| 3 | Suggestions that cannot be applied | Unclear, old and conflicting cases give no suggestion |
| 4 | Approval with made-up suggestions | Late, repeated and changed approvals are refused |
| 5 | The executor, on made-up data | Each change has one approval and one log row, and a failure changes nothing |
| 6 | One real kind of fix, after the owner agrees | Each fix is confirmed by the final check |

Hand-entered sources need the time when they were loaded before step 1. Most of them do not store it yet.

## Open questions

| Part | Question | Proposed answer |
|---|---|---|
| Analytics | Where do the pages run? | Compare a small private web page with a ready-made tool, by cost and sign-in, before the page is built |
| Analytics | Which categories start as private? | A person chooses, outside this repository |
| Analytics | Which source gives the other prices? | One official source for each kind, decided before prices and net worth |
| Analytics | How long does the spreadsheet stay? | Until two complete months agree with the Money page |
| Ask your data | Which AI provider may see amounts and payment texts? | The owner decides before step 3, after reading how long it keeps them and if it trains on them |
| Taxation | In which form does the adviser get it? | One Excel file for the year, made from the views, with the list of proofs |
| Taxation | When does it calculate the tax? | As the last step, and only with rules that the adviser confirmed |
| Taxation | Command or Lambda first? | The command. Nobody has to wait for new infrastructure. |
| Taxation | Which year comes first? | FY2025-26, because its reports are complete |
| Taxation | Is the filed return stored? | Only its totals, later, to show what was declared |
| AI audit | How does the owner approve a fix? | On the Money page, after the sign-in. Signed email replies are the alternative. |
| AI audit | Is the help worth its cost? | Decide after two audits that only read |
