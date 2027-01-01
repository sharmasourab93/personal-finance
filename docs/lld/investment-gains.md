# Low-level design: investment gains

How the cost and gain of each sale are calculated. The [data model](../data-model.md#4-gains) has a simple example and the
tables, and the [proposals](../proposals.md#3-investment-gains) say what follows. All examples are made up.

## Contents

1. [Rules](#1-rules)
2. [Steps](#2-steps)
3. [Reasons](#3-reasons)
4. [Run it](#4-run-it)

## 1. Rules

| Rule | Meaning |
|---|---|
| **First bought, first sold** | For each account apart, as [the tax department says](https://www.incometaxindia.gov.in/w/768-circular-no.-768-dated-24-6-1998-1) for demat accounts |
| **Gain = received − paid** | After all fees of the sale and the purchase |
| **A move between own accounts is not a sale** | The oldest units move first, with their date and cost |
| **A fund switch is a sale and a purchase** | An NPS switch is not. It moves the cost to the other scheme. |
| **A demerger moves cost** | The new shares keep the old purchase date |
| **The trade date decides the year** | And not the day on which the money arrived |
| **Unknown is not zero** | A sale with an unknown cost has no gain |
| **Currencies stay apart** | Dollars and rupees are never added up |

**Example with a move:**

| Event | Account | Units | Money |
|---|---|---|---|
| Bought in June | A | 100 | 1,000 paid |
| Bought in January | A | 100 | 1,200 paid |
| Moved in February | A to B | 150 | |
| Sold in August | B | 120 | 1,560 received |

The move takes 100 units of June and 50 of January. The sale uses 100 of June (1,000) and 20 of January (240), so the gain is
1,560 − 1,240 = **320**.

## 2. Steps

1. Read the purchases, sales, moves and fees, each with what proves it.
2. Find which purchases were still held when the ledger begins. They must equal the opening units.
3. Sort by trade date. On one day, purchases come before moves, and moves before sales.
4. Use the oldest units of the account for each sale.
5. Compare the units and the cost that are left with CDSL.
6. Save a new calculation only when the result changed. An old one is never changed.

Units and totals must agree within 0.001, and an amount within 0.01 of the bank. The code is in
[`ledger/gains/`](../../personal_finance/ledger/gains), without SQL.

## 3. Reasons

| Reason | Meaning | Gain |
|---|---|---|
| `lots_differ` | The older purchases do not give the opening units | None |
| `units_missing` | The account sold more than was bought there | None |
| `cost_missing`, `money_missing` | A cost or an amount is unknown | None |
| `units_differ`, `printed_cost_differs` | The units or the cost left are not what CDSL prints | Shown, but look at it first |
| `account_missing`, `demat_fee_missing` | The account, or the demat fee, is not known yet | Shown, but look at it first |
| `money_differs` | The sources have different amounts. The bank is used. | Shown |
| `fee_unexplained` | The price and the known fees do not give the amount | Shown |
| `date_not_exact` | No single day has the right price. The date of CDSL or the report is used. | Shown |

The command also prints `entry_missing`, `move_incomplete`, `demerger_differs` and `rules_missing`, which belong to no single
purchase or sale.

## 4. Run it

After a ledger run, from `personal_finance/`, with AWS credentials and `AURORA_CONNECTION`:

```shell
python -m ledger.calculate_gains         # shows the result and saves nothing
python -m ledger.calculate_gains --save
```

- It needs the accounts in `holding_accounts`, with the same names as in `investment_transactions`. Their identifiers are the
  numbers that CDSL prints, `broker:zerodha` for the account of the broker, and `us` for the US account.
- The screen shows private totals, so never run it where the output is kept.
