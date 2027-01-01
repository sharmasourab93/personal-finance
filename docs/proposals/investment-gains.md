# Investment gains

**Built.** A person starts the calculation after a ledger run, with `python -m ledger.calculate_gains`. The
[data model](../data-model.md#4-gains) explains it with a simple example and describes its tables. This page has the rules, and
what follows. See [all proposals](../proposals.md).

Never add amounts, names, account references or holdings here. The examples are made up.

## Contents

1. [Goal](#1-goal)
2. [Rules](#2-rules)
3. [The calculation](#3-the-calculation)
4. [Reasons instead of a gain](#4-reasons-instead-of-a-gain)
5. [What follows](#5-what-follows)
   - [5.1 Evidence of each sale](#51-evidence-of-each-sale)
   - [5.2 Comparison with official reports](#52-comparison-with-official-reports)
   - [5.3 The yearly close](#53-the-yearly-close)
   - [5.4 Gains in the summaries](#54-gains-in-the-summaries)

## 1. Goal

Answer for each financial year, with evidence: what was invested, what was redeemed, what it cost, and what the profit or loss
was.

| Value | Must agree within |
|---|---|
| Units, and totals that we calculate | 0.001 |
| An amount against the bank or a report | 0.01 |

## 2. Rules

1. **First bought, first sold, in each account.** The units of one account never pay for a sale in another.
   [Circular 768](https://www.incometaxindia.gov.in/w/768-circular-no.-768-dated-24-6-1998-1) of the tax department says the
   same for demat accounts.
2. **Gain = what was received − what was paid,** after all fees of the sale and the purchase.
3. **A transfer between own accounts is not a sale.** The oldest units move first, with their date and cost.
4. **A fund switch is a sale and a purchase.** An NPS switch is not. It moves the cost to the other scheme.
5. **A demerger moves cost.** The new shares keep the old purchase date.
6. **The trade date decides the year of a gain.** The bank date decides the month in which money arrived.
7. **Unknown is not zero.** A sale with an unknown cost has no gain.
8. **Each currency stays apart.**
9. **Interest is not a gain.** What is not sold is not income.

| Made-up example with a transfer | Account | Units | Money |
|---|---|---|---|
| Bought in June | A | 100 | 1,000 paid |
| Bought in January | A | 100 | 1,200 paid |
| Moved in February | A to B | 150 | |
| Sold in August | B | 120 | 1,560 received |

The move takes 100 units of June and 50 of January. The sale uses 100 of June (1,000) and 20 of January (240), so the gain is
1,560 − 1,240 = **320**. Account B keeps 30 units, and account A keeps 50.

## 3. The calculation

1. Read the purchases, sales, moves and charges, each with what proves it.
2. Find which purchases were still held when the ledger begins. They must equal the opening units of the asset.
3. Sort by trade date. On one day, purchases come before moves, and moves before sales.
4. Use the oldest units of the account for each sale.
5. Compare the units and the cost that are left with CDSL.
6. Save a new calculation only when the result changed. An old one is never changed.

The code is in [`ledger/gains/`](../../personal_finance/ledger/gains), without SQL.

## 4. Reasons instead of a gain

| Reason | Meaning | Gain |
|---|---|---|
| `lots_differ` | The older purchases do not give the opening units | None |
| `units_missing` | The account sold more than was bought there | None |
| `cost_missing`, `money_missing` | A cost or an amount is unknown | None |
| `units_differ` | The units left are not what CDSL prints | To review |
| `printed_cost_differs` | The cost left is not what CDSL prints | To review |
| `money_differs` | The sources have different amounts. The bank is used. | Shown |
| `fee_unexplained` | The price and the known fees do not give the amount | Shown |
| `date_not_exact` | No single day has the right price. The date of CDSL or the report is used. | Shown |
| `account_missing`, `demat_fee_missing` | The account, or the demat fee, is not known yet | To review |

The command also prints `entry_missing`, `move_incomplete`, `demerger_differs` and `rules_missing`, which belong to no single
purchase or sale.

## 5. What follows

These parts are updated when they are built.

### 5.1 Evidence of each sale

| Level | Meaning |
|---|---|
| **Proven** | Units, cost, money, price and fees each have a second source |
| **Partly proven** | The gain is known, but one fact has only one source |
| **Not known** | Something is missing, so no gain is shown |

### 5.2 Comparison with official reports

The reports of brokers and registrars, and the AIS, are compared with our gains and never copied. A broker sees only its own
side, so a transfer between own accounts can look like a sale there. Each difference needs a reason.

### 5.3 The yearly close

After the March statements, a person approves the year when:

1. every account has a statement up to 31 March,
2. every sale has a cost and its proof,
3. every check passes, and
4. every official report agrees, or has a reason.

A later change does not alter an approved year. It is shown next to it.

### 5.4 Gains in the summaries

A sale is split into its cost, which is money that comes back, and its gain, which gets a line of its own. The lines still add
up to what the bank moved.
