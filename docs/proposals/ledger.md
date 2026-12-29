# Ledger

**Planned, for review.** The source layer says what each statement printed. The ledger says what it
meant, so that money moved between your own accounts is never counted as spending or income. Nothing
here is built. The [data model](../data-model.md#planned-ledger) explains why it is needed. See
[all proposals](README.md).

Never add amounts, names, account references or holdings here.

## Scope

- Start with the current and the previous financial year, from 1 April 2025. Older rows stay
  in the source tables, and gaps in them do not hold up the ledger.
- A holding bought before that date enters as an opening position.
- Finish the [data tests](next-sources.md#data-tests) first. The ledger cannot repair a missing or
  repeated row.
- Out of scope: tax calculations, prices and reports. They belong to the analytics layer.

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
| Cash withdrawn and spent | The bank shows only the withdrawal | Treat it as a transfer to cash |
| Life insurance with a cash value | The bank shows only the premium | Give premiums their own category from the start. The policy becomes an asset later. |

## Known gaps in the statements

- **Scapia card:** alerts only. Its PDF password changes every month, so the statements are not
  loaded. Spending on it is provisional and cannot be checked against a printed total. Fees,
  interest and refunds without an alert are missed. The bank payment is the only check.
- **Central Bank of India:** the account has no source for now. Money sent there is a transfer to an
  own account, not spending.
- **Months the bank never emailed:** they stay missing. The ledger marks the month as incomplete.

## How it works

Each real event is stored once, as two or more **postings that add up to zero**. A posting adds an
amount to an own account, an outside person, or a category such as groceries or salary.

| Event | Postings |
|---|---|
| Card purchase | Card owes more, groceries go up |
| Card bill paid | Bank goes down, card owes less. No spending. |
| Transfer | One own account goes down, another goes up |
| Loan instalment | Bank goes down, loan goes down by the principal, interest goes up |

If one side is missing, the event does not add up and cannot be saved.

**Proposed tables**, in a `ledger` schema:

| Table | Holds |
|---|---|
| `accounts` | Own accounts, cards, loans, broker cash, cash and people who owe money, with the source accounts each one covers |
| `categories` | Income and spending categories |
| `events` | Date, kind, status, and the rule or person that decided it |
| `postings` | Event, account or category, amount, currency and the source row it came from |
| `matches` | Suggested, confirmed and rejected links between source rows, with the rule that found them |
| `category_rules` | Text patterns that suggest a category |

Account names and rules can be private. Load them from a private file, like the bond rows.

## Rules

### Evidence

1. **Never change a source row.** The ledger points to it by `source_record_id`, not by
   `transaction_hash`, which can repeat.
2. **Use only rows from a `COMPLETED` statement.** Alerts stay provisional. They never enter a
   confirmed total, and Scapia is reported apart until it has another source.
3. **Use each row once.** One row can be split between postings, but the parts must equal it.
4. **Count an overlap once.** Two statements of one account can print the same row. Equal rows inside
   one statement are real and are both kept.
5. **Lose nothing.** Every row in scope is posted, linked as an overlap, or waiting for review. The
   three counts must equal the source count.

### Matching

6. **Suggest, then confirm.** Start from the rules that match bond interest to bank rows. A rule can
   confirm its own matches only after a person has checked a sample and found no mistakes.
7. **Look for a match in this order:** the same reference number, then the same amount, the opposite
   direction and a close date. Similar text alone is never enough.
8. **One candidate only.** With two or more, leave the row for review.
9. **Amounts must be equal.** A rule that allows a difference must say how much and why, and the
   difference gets its own posting, such as a fee or tax.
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
| **Salary** | Post the gross pay from the slip. Split it into net pay, tax, provident fund, share plan and other deductions. The bank credit must equal the net pay. |
| **Employer contributions** | Income and an asset at the same time. They never reach the bank. |
| **Broker funding** | A transfer to broker cash. Buying is a second event, from broker cash to the holding. |
| **Share and fund orders** | Take the units from one source for each asset, and use CDSL only as a check. Charges get their own posting. |
| **Dividends and interest** | Income before tax. Tax deducted is a separate posting, and the bank credit is what is left. |
| **NPS, EPF and PPF** | A deposit is a transfer. Interest or growth inside the account has no bank row. |
| **Fixed deposit** | Opening it is a transfer. At maturity, the principal is a transfer and only the interest is income. |
| **Loan** | Only the interest is spending. A fixed amount that the bank takes on top of the schedule is a fee until it is explained. |
| **Money lent** | A transfer to that person. A repayment lowers what they owe. It is spending only when written off. |
| **Cash** | A withdrawal is a transfer to cash. Cash spending is typed by hand, and the rest stays as cash. |
| **Foreign currency** | Keep the original amount, the currency and the rate. Each currency must add up to zero through an exchange posting. |
| **Splits and demergers** | Move units and cost only. They create no income. |

### Categories, dates and missing data

11. **Never guess a category.** A row without a rule is shown as uncategorised.
12. **A person's choice beats a rule.** A new rule never changes a confirmed row.
13. **Use the transaction date.** The financial year runs from April to March.
14. **Missing is not zero.** Show an unknown cost, price or balance as missing.
15. **Mark incomplete months.** Each account and month is complete, incomplete or unused. A total that
    includes an incomplete month says so.
16. **Use `Decimal` and `numeric`,** without rounding.
17. **Open every account on 1 April 2025** with the printed balance. Opening balances are not income.

## Checks that must always pass

| Check | Compares |
|---|---|
| Events | The postings of each event add up to zero in each currency |
| Rows | Posted, overlapping and waiting rows equal the source rows |
| Bank | The ledger balance equals the printed balance on each statement date |
| Card | Purchases, fees, refunds and payments explain the change in what is owed, where the statement prints it |
| Transfers | No confirmed transfer has only one side, apart from accounts without a source |
| Salary | Gross pay less deductions equals net pay and the bank credit |
| Loan | The balance equals `loan_payments` |
| Holdings | Units equal the CDSL, NPS and Vested units on the same date |

## Order of work

Each step needs its own review, a migration, synthetic tests and a check on real rows.

1. **Accounts and opening balances.** Prove the bank check before adding meaning.
2. **Transfers and card payments.** Everything else depends on these.
3. **Categories, refunds and fees.** Spending totals become usable here.
4. **Salary and deductions.**
5. **Investments:** broker funding, orders, bonds, NPS, EPF, PPF and the share plan.
6. **Fixed deposits, the loan, money lent and cash.**
7. **Alerts,** with [notification matching](notification-matching.md).

The ledger is ready when every check passes for the period, and one month agrees with the
maintainer's spreadsheet or each difference is explained.

## Decisions to make

| Question | Suggestion |
|---|---|
| Where does it run? | A command the maintainer starts after a monthly load. No new Lambda until the rules are stable. |
| How are matches confirmed? | A review query and a private command, as with bond interest |
| Which categories? | The ones in the spreadsheet, so that the two can be compared |
| Is cashback income? | No. It lowers spending. |
| How are card instalments split? | Check first what the card statement prints |
| How does BookKeeper stay unable to change the ledger? | A separate database role for the ledger |
