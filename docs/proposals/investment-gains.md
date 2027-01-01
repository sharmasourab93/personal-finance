# Investment gains

**Partly built.** The tables, the typed transactions and the official prices are on dev. A person starts the calculation
with `python -m ledger.calculate_gains`, and the first result is saved. In the [plan](#plan-point-by-point), points 1a
to 4a, 5 and 7 are done. Its SQL checks, and steps 2 and 3, are not built. It extends
the [ledger](ledger.md), which already says that a sale is split into its cost and its gain. See
[all proposals](README.md).

Never add amounts, names, account references or holdings here. The examples are made up.

**Contents:** [goal](#goal), [what the analysis found](#what-the-analysis-found), [rules](#rules),
[step 1: costs and gains](#step-1-costs-and-gains), [step 2: evidence and the year-end close](#step-2-evidence-and-the-year-end-close),
[step 3: income and the yearly summary](#step-3-income-and-the-yearly-summary), [plan](#plan-point-by-point),
[ready for taxes](#ready-for-taxes), [limits](#limits) and [decisions](#decisions).

## Goal

After 31 March, answer these questions for the financial year, with evidence for each number:

1. What was invested?
2. What was redeemed, and what did it cost?
3. What was the profit or loss, and which fees are in it?

### What accurate means

| Value | Must agree within | Why |
|---|---|---|
| Units | 0.001 | Statements print three decimals. Foreign shares and the share plan print more, and all are kept. |
| Totals that we calculate | 0.001 rupees | Cost is never rounded while it is split, so nothing is lost |
| An amount against the bank or a report | 0.01 rupees | Banks do not print anything smaller than one paisa |
| A price against the official price | Equal | AMFI publishes four decimals |

A gain is **proven** only when all of its checks pass. Otherwise it says what is missing. It is never rounded until it
fits.

## What the analysis found

The method was tested on the data in dev with read-only queries. Nothing was saved.

### What works

| Test | Result |
|---|---|
| Fund prices against the files of AMFI | 132 of 132 are equal |
| Fund sales: units × price, less tax and exit load, against the amount paid | 20 of 20 agree within 0.01 rupees |
| Fund purchases: units × price, plus stamp duty, against the amount paid | 109 of 109 agree. One is a switch whose two sides prove each other. |
| Units left in each account against CDSL | All equal |
| Cost of a folio against the cost that CDSL prints | Equal after each sale |

Eight more purchases, all before the ledger starts, have no stored amount. Their price gives a whole rupee amount,
which is how they were ordered.

### What is wrong or missing today

| # | Gap | Effect |
|---|---|---|
| 1 | A sale counts whole as redeemed | No gain or loss reaches income |
| 2 | Many fund entries have no amount | Their gain cannot be calculated |
| 3 | What was held at the start is one entry for each asset | Nobody can tell which units were sold first |
| 4 | The demat account or folio of a unit is not stored | Units of two accounts are mixed. Transfers between own accounts are dropped. |
| 5 | A fund report is dated by its email, one to four days late | A sale near 31 March can land in the wrong year |
| 6 | Fees are one number, or are missing | The tax on a sale cannot be told apart, and an exit load stayed hidden |
| 7 | Yearly fees and late fees of the broker are in no total | Costs are too low |
| 8 | A switch has no bank row | Its gain would be lost |
| 9 | Some opening costs come only from a spreadsheet | They are not proven. The interest of one gold bond showed that its cost was wrong, and it was corrected. |

### The typed transactions

A person has kept each purchase and sale in a spreadsheet, with its date, units, price and order number. All of its fund
rows were compared with CDSL, the official prices and the bank:

- Almost all agree. With the bank payments, they give the amount of every fund entry that has none (gap 2).
- They give the date and cost of each purchase before 1 April 2025 (gap 3), except for one old folio. CDSL prints only
  the total cost of that folio.
- A few rows were wrong: swapped amounts, a balancing row, or rounded units. Each was corrected from CDSL or the bank.
- After the corrections, the units left of each fund equal the ledger.

So these transactions are the base of the calculation, and not only a comparison.

## Rules

1. **First bought, first sold, in each account.** The units of one demat account or folio never pay for a sale in
   another. [Circular 768](https://www.incometaxindia.gov.in/w/768-circular-no.-768-dated-24-6-1998-1) of the tax
   department says the same for demat accounts.
2. **Gain = what was received − what was paid.** Received is after all fees of the sale. Paid includes all fees of the
   purchase.
3. **A transfer between own accounts is not a sale.** The oldest units move first, with their purchase date and cost.
4. **A fund switch is a sale and a purchase.** An NPS switch is not: it moves the cost to the other scheme.
5. **A demerger moves cost.** The new shares keep the old purchase date, and the parts add up to the old cost.
6. **The trade date decides the year of a gain.** The bank date decides the month in which money arrived.
7. **Unknown is not zero.** A sale with an unknown cost has no gain, and the year says that it is not complete.
8. **Each currency stays apart** until an exchange rate with a source exists.
9. **Interest is not a gain.** The interest of a bond stays income of its own. A bond shows both, because its price can
   contain interest that the buyer paid in advance.
10. **What is not sold is not income.** Its value can be shown, but apart.

### Example

| Event | Account | Units | Money |
|---|---|---|---|
| Bought in June 2025 | A | 100 | 1,000.00 paid |
| Bought in January 2026 | A | 100 | 1,200.00 paid |
| Moved in February 2026 | A to B | 150 | |
| Sold in August 2026 | B | 120 | 1,559.98 received |

- The move takes 100 units of June and 50 of January. 50 units of January stay in A.
- The sale uses 100 units of June, which cost 1,000.00, and 20 of January, which cost 240.00.
- The gain is 1,559.98 − 1,240.00 = **319.98**. Account B keeps 30 units with a cost of 360.00.
- The 100 units were held for more than one year, and the 20 were not. Taxes need this split.

## Step 1: costs and gains

### New tables

| Table | One row for each | Filled by |
|---|---|---|
| `source.fund_prices` | Fund and day, with the official price | A loader that reads AMFI, started by a person |
| `ledger.holding_accounts` | Demat account or folio, with a short name and its identifiers | A person |
| `source.investment_transactions` | Typed purchase or sale of a fund or share: day, units, price, amount, fees and proof. A corrected row keeps what was typed. | A person |
| `ledger.entry_details` | Purchase or sale in one calculation: account, trade date, price, money and the proof of each. Stamp duty, securities tax, exit load and other fees are apart. | The job |
| `ledger.gain_calculations` | Complete calculation, with its time, code version and a hash of the result | The job |
| `ledger.gain_lots` | Part of a purchase: account, units, cost and both dates. Without a sale, it is still held. | The job |

Step 2 uses `ledger.outside_gains` and `ledger.year_closes`, so there are eight new tables. Transfers between own
accounts are read from CDSL in every run and need no table.

`investment_transactions` comes first, in a pull request of its own, because it is useful without the rest. Its view
`source.v_investment_returns` already gives the simple return of everything that is completely sold:

> return = (received − paid) ÷ paid

The job is needed for what this cannot answer: the gain of a partial sale, the gain of one financial year, and the days
that each unit was held. Bonds and the US account keep their own tables with the same facts.

Five choices keep this safe:

- **One fact is counted once.** Typed transactions never become ledger entries. They give a cost, date or amount to an
  entry that exists. One without an entry since 1 April 2025, or an entry without one, is a finding.
- **`asset_entries` does not change.** Its keys and dates stay, so confirmed links stay valid.
- **The job never writes to a table of a person.** Typed costs cannot be overwritten, and no deployment order matters.
- **A calculation is added, never changed.** The job cannot delete, and a late statement can change older sales. So it
  saves a complete new calculation, and only when the result is different. Older ones show what was known before,
  with the proof of each fact at that time.
- **A cost is stored exactly.** The last sale of a lot takes the rest of its cost, so the parts always add up.

### Where each fact comes from

| Fact | First choice | Otherwise |
|---|---|---|
| Units and account | CDSL movement | The report, until the next CDSL statement arrives |
| Trade date of a fund | The day whose official price gives the amount, in the days before CDSL moves the units | The CDSL date, marked as not exact |
| Trade date of a share | Contract note | The trading day before CDSL received it |
| Purchases before 1 April 2025 | Typed transaction, confirmed by CDSL | An opening with the cost that CDSL prints |
| Money paid | Confirmed bank payment | Report with its stamp duty, then the typed transaction |
| Money received | Confirmed bank payment | Report, then the typed transaction |
| Fees of a fund sale | Units × price − money received, explained by the known rates | `unexplained`, which is a finding |
| Fees of a share | Contract note, and the demat fee in the broker ledger | None |

- **The price must be compared after tax.** In the test, comparing without it chose a day that was four days wrong.
- **Two sources that differ are a finding.** The job does not choose the nicer one.
- A purchase in the last days of March that CDSL shows in April belongs to March.
- Yearly and late fees of a broker are kept as fees of the account. They belong to no single sale.

### The calculation

A person starts it after a ledger run, with `python -m ledger.calculate_gains`. It is not a stage of the job, because gains
are needed when somebody looks at a year, and not after each email. The work is in `ledger/gains/`, as pure code without
SQL:

1. Read the entries, typed transactions, moves and charges.
2. Use the typed purchases and sales before 1 April 2025 to find the lots that were still held on that day.
3. Stop for an asset when these lots do not equal its opening units. Other assets continue.
4. Sort by trade date. On one day, purchases come before moves, and moves before sales.
5. Use the oldest lots of the account. If units are missing, record `units_missing` and give no gain.
6. Compare the hash with the last calculation. Save all rows in one transaction, or nothing.

A problem gets a fixed reason in `entry_details`:

| Reason | Meaning |
|---|---|
| `lots_differ` | The purchases before April 2025 do not give the opening units. There is no gain. |
| `units_missing` | The account sold more than was bought there. There is no gain. |
| `cost_missing`, `money_missing` | A cost or an amount is unknown. There is no gain. |
| `units_differ` | The units left in an account are not what CDSL prints |
| `printed_cost_differs` | The units left in a folio do not cost what CDSL prints. The gain is probably wrong. |
| `money_differs` | The bank, the report or the typed row have different amounts. The bank is used. |
| `fee_unexplained` | The price and the known fees do not give the amount |
| `date_not_exact` | No single day has the right price. The date of CDSL or the report is used. |
| `account_missing`, `demat_fee_missing` | Nobody knows the account, or the demat fee is not in the broker ledger yet |

The command also prints findings that belong to no single entry: `entry_missing`, `move_incomplete`,
`demerger_differs` and `rules_missing`.

**An average cost is not enough for an opening.** When a folio was partly sold, its opening needs one typed row for each
cost that CDSL proves. One row with the average gives a wrong gain in each year. The check of the printed cost finds this.

### Checks in `ledger.v_checks`

| # | Check | Must be true |
|---|---|---|
| 1 | Units | The lots left in each account equal the last CDSL statement |
| 2 | Cost | Opening cost + purchases + cost moved in = cost of sales + cost of what is left |
| 3 | Gain | Received − cost of sales = the sum of all gains |
| 4 | Use | The parts of a sale add up to its units, and no lot is used twice |
| 5 | Money | Each purchase and sale equals its bank payment, or is a switch or broker trade |
| 6 | Price | The price equals the official price of the trade date |
| 7 | Fees | Nothing is left unexplained above 0.01 rupees |
| 8 | Printed cost | The cost of a folio equals the cost that CDSL prints |
| 9 | Bond interest | The interest received fits the units, the rate and the issue price |

Checks 2 to 4 find mistakes in the calculation. Checks 1 and 5 to 9 compare with somebody else, so they can find
mistakes in the data. A check without data says `NOT CHECKED`.

### Step 1 is done when

- Every fund, share and bond entry since 1 April 2025 has a cost or a reason why not.
- The result equals the separate test calculation of this analysis, for each sale.
- A second run saves nothing new.

## Step 2: evidence and the year-end close

### Views

| View | Shows |
|---|---|
| `analytics.v_gains` | Each sale: dates, units, cost, fees, money received, gain and its evidence |
| `analytics.v_gain_lots` | The purchases behind each sale, with the days that they were held |
| `analytics.v_gain_evidence` | Each sale with the report, bank row, CDSL movement and price that prove it |
| `analytics.v_yearly_gains` | One row for each year, kind and currency: invested, redeemed at cost, fees, gain, and sales without proof |
| `analytics.v_year_close` | The list below, with `DONE`, `LOOK` or `WAITING` for each line |

### Evidence of a sale

| Level | Meaning |
|---|---|
| **Proven** | Units, cost, money, price and fees are each confirmed by a second source |
| **Partly proven** | The gain is known, but one fact has only one source. The view names it. |
| **Not known** | A cost, unit or amount is missing. No gain is shown. |

### Comparison with outside reports

`ledger.outside_gains` holds the totals of the official reports: year, source, asset, units sold, cost, money received
and gain. A person types or loads them. A difference above 0.01 rupees needs a reason from a fixed list:

- `tax_not_deducted`: the report leaves out the securities tax, as tax rules demand.
- `rounding`: at most 0.01 for each lot.
- `cost_unknown_to_broker`: units that arrived from another account can have no cost in the report.
- `transfer_counted_as_sale`: the report sells units that only moved to another own account.
- `earlier_sale_missing`: the report does not know a sale at another broker.
- `report_wrong`: with the proof.

The table does not accept `transfer_counted_as_sale` and `earlier_sale_missing` yet. They need a migration.

| Report | Proves | Needed for |
|---|---|---|
| Tax report of the current broker | Shares and demat funds that were sold there | Both years |
| Gains report and contract notes of the former broker | Its sales, and the cost of shares bought there | FY2025-26 and the opening costs |
| Gains and full account statement of CAMS and KFintech | Funds in a folio, with each old purchase date | Both years |
| Annual Information Statement of the tax department | That no sale is missing | Both years |
| Gold bond certificates | Issue price, units and dates | The opening costs |

### The close

| When | What |
|---|---|
| 1 April | The result is complete but provisional. The last trades can still wait for CDSL. |
| Until about 15 April | The bank, broker and CDSL statements for March arrive. The normal ledger run updates the result. |
| Then | `v_year_close` must show `DONE` for each line |
| Last | A person approves the year in `ledger.year_closes`, which stores the number of the calculation |

`v_year_close` asks:

1. Does every account have a statement that reaches 31 March?
2. Does every sale have a cost, and is every sale proven?
3. Do all checks of step 1 pass?
4. Does each outside report agree, or have a reason?
5. Is every switch, demerger and transfer complete on both sides?
6. Which trades were made before 31 March and paid after it?

A later change does not alter an approved year. It shows a line: what changed, by how much, and why.

### Step 2 is done when

FY2025-26, which has ended, is closed with this list. FY2026-27 then uses the same list in April 2027.

## Step 3: income and the yearly summary

Only a proven or partly proven gain counts. A sale without a known cost stays whole as redeemed, and the summary counts
how many there are.

### How a sale is counted

| Case | Redeemed | Income | Also |
|---|---|---|---|
| Sale paid to the bank, with a profit | The cost | The gain | |
| Sale paid to the bank, with a loss | The cost, which is more than the bank row | The loss, below zero | |
| Fund switch | | The gain | The same amount as invested in the new fund |
| Share sale whose money stays at the broker | | The gain or loss | The same amount as invested, in broker cash |
| Yearly and late fees of the broker | | | An expense, and the same amount less in broker cash |

**In each case the lines add up to what the bank moved.** A test checks it for every month.

- Gains use the categories that exist: `Capital gains` with funds, shares, and bonds and deposits.
- The interest of fixed deposits already works this way in `v_breakdown`.
- Gains in dollars stay in the lines for dollars.

### In the summaries

- `v_summary_lines` gets a section **Gains**, apart from Income.
- `v_monthly_summary` and `v_yearly_summary` get `realised_gains` and `sales_without_cost`, as their last columns.
- `saved` does not include gains, so it still means what was kept of the salary and other income.
- `redeemed` falls by the gains, so `net_invested` becomes the cost of what was added.
- A sale in March that is paid in April is in the gains of the old year and in the bank month of the new one. A line in
  `v_yearly_gains` shows the difference.

### Step 3 is done when

- Income, investments and redemptions add up to the same bank movement as before, for every month.
- The gains in the summary equal `v_yearly_gains`, apart from the sales across 31 March.

## Plan, point by point

Each point is one pull request or one approval. The next begins only when the check has passed.

| # | Work | Who | Passed when |
|---|---|---|---|
| **Step 1** | | | |
| 1a | Migration with `investment_transactions` and its simple return | Code | The PostgreSQL test passes, and nothing that exists changes |
| 1b | Load the typed transactions, after a trial | Approval | The units left of each fund equal the ledger |
| 1c | Migration with the prices, and their loader, run once for all funds | Code, then approval | Every stored trade price is equal |
| 2 | Migration with the other tables, and grants for the job on all of them | Code | The PostgreSQL test passes |
| 3 | `ledger/gains/`: lots, moves, demergers, switches and fees | Code | Tests with made-up data, including the example above |
| 4a | The command `calculate_gains` | Code | A second run saves nothing |
| 4b | Its checks in `ledger.v_checks` | Code | Each check passes, or says what is missing |
| 5 | Save the accounts, after a trial | Approval | The lots on 1 April 2025 equal the opening units of each asset |
| 6 | Compare the gold bond costs with their certificates | Certificate | The interest check passes |
| 7 | Run the ledger and compare with the test calculation | Approval | Each sale is equal |
| **Step 2** | | | |
| 8 | The evidence views and the close | Code | Each sale shows its level and its sources |
| 9 | Download the outside reports | Person | One for each row of the table above |
| 10 | Load and compare them | Approval | No difference without a reason |
| 11 | Close FY2025-26 | Person | `v_year_close` shows only `DONE` |
| **Step 3** | | | |
| 12 | Gains in `v_breakdown` and the summaries | Code | Every month still adds up to the bank |
| 13 | Compare both years before and after | Person | Only gains, redeemed, invested and broker fees change |
| **Year end** | | | |
| 14 | Trial close on 31 January 2027 | Person | Only sources that are not there yet are `WAITING` |
| 15 | Close FY2026-27 after the March statements, about 15 April 2027 | Person | `v_year_close` shows only `DONE` |

### Size of the change

An estimate, from the size of similar parts of the ledger:

| Part | New lines | Lines changed in existing files |
|---|---|---|
| Migrations and views | about 700 | none, because an applied migration is never edited |
| `ledger/gains/`, its stage and its storage | about 700 | about 100, in `demat.py`, `storage/assets.py` and `stages/__init__.py` |
| Price loader | about 120 | none |
| Tests | about 1,000 | about 50 |

- **Not touched:** the Email Reader, BookKeeper, the infrastructure, existing tables and stored source rows.
- **Largest risk in step 1:** the reader of CDSL units must learn the account without changing any source key. The job
  cannot delete, so a new key would count an asset twice. A test must pin the keys first.
- **Largest risk in step 3:** it changes totals that people already use. Point 13 compares them before and after.
- Steps 1 and 2 only add. Without step 3, every existing report stays the same.

### Tests

- **Made-up cases:** partial sales, two accounts, a move, a switch, a demerger, a loss, an exit load, a missing cost,
  two sales on one day, and a late statement.
- **Random cases:** for any mix of purchases, moves and sales, units and cost must always add up.
- **Two calculations:** the SQL check adds up the totals again without using the Python result.
- **Year border:** trades on 31 March and 1 April, and a sale paid in the next year.

## Ready for taxes

Step 1 stores what a later tax phase needs, but calculates no tax. Rules change, so each one must be checked again and
stored with the year it applies to.

| Needed | Why |
|---|---|
| Both dates of each lot | The days held decide between short and long term |
| Securities tax apart from other fees | It is part of the real loss or profit, but [section 72(3)](https://www.caclubindia.com/acts/33475-mode-of-computation-of-capital-gains-income-tax-act-2025.asp) does not allow it to lower a taxable gain |
| The tax kind of each fund | Equity, debt and mixed funds have [different rules](https://www.icicipruamc.com/blob/knowledgecentre/tax_reckoner/Tax%20Reckoner%202026-27.pdf) |
| How a gold bond was bought | Since April 2026, sources say that only an original buyer who holds it to the end [pays no tax](https://www.nism.ac.in/how-budget-2026-changes-sovereign-gold-bond-sgb-taxation/) |
| Losses of earlier years | They can lower later gains when the return was filed in time |
| Exchange rates | Foreign gains are taxed in rupees |

So a year has two results that are both right: the **gain in money**, after all fees, and later the **taxable gain**.
`tax_not_deducted` explains the difference. A tax adviser should confirm the rules before the first return that uses
them.

## Limits

- **Shares bought before the contract notes** have a date from CDSL, but their price has no second source. A contract note
  would prove it.
- **Old purchase dates of one folio are not known.** CDSL proves the cost of each sale, but not each purchase date.
  The full statement of CAMS or KFintech has them.
- **Opening costs of shares have one source,** until a contract note or broker report confirms them.
- **A broker report can miss costs** of units that came from another account. It is a second opinion, not the truth.
- **Gains of the US account stay in dollars.**
- Gold, silver, employer shares, EPF, PPF and NPS have no sale yet. A sale of them stops with a reason until its rules
  are written.
- Prices of what is held today are not part of these steps. Short-term and long-term totals belong to
  [taxation](future-proposals.md#2-taxation).

## Decisions

| # | Question | Proposed answer |
|---|---|---|
| 1 | Do gains count as saved? | No. They get their own line. |
| 2 | Do gains without full proof count as income? | Yes when only a second source is missing, and the summary marks them. Never when the cost is unknown. |
| 3 | What happens to an approved year when data changes? | It stays as it is, and the change is shown |
| 4 | Who loads prices? | A script that a person starts. It is not used again before [prices and net worth](future-proposals.md#prices-and-net-worth) are built. The prices only confirm trade dates: on 1 January 2027, every gain was the same without them. |
| 5 | Does the spreadsheet stay in use? | It can. New rows are compared with the emails, contract notes and CDSL before they are added. |
