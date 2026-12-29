# Ledger

**Planned.** This page collects what the ledger needs before it is designed. The
[data model](../data-model.md#planned-ledger) explains why it is needed. See [all proposals](README.md).

Never add amounts, names, account references or holdings here.

## Scope

- Start with the current and the previous financial year, from 1 April 2025. Older rows stay
  in the source tables, and gaps in them do not hold up the ledger.
- A holding bought before that date enters as an opening position.

## Details that no statement gives

| Item | Why the ledger needs it | Plan |
|---|---|---|
| Loan schedule | The bank shows one payment. Only the principal reduces the loan, and only the interest is spending. | Load once into `loan_payments`. The loan is repaid. |
| Card purchases paid in instalments | One instalment holds principal, interest and tax | Check first whether the card statement prints the parts |
| Fixed deposits | The rate, maturity and purpose may not be printed. A renewal may leave no bank row. | Build from bank rows, and type what is missing |
| Splits and demergers | Units change without a purchase, and the cost must be divided | Typed by hand into `holding_changes` |
| Cost of older holdings | CDSL shows units without a cost | Opening row in `holding_changes` on 1 April 2025, with the cost from the broker |
| Fund orders before the first Coin report | CDSL may show the units without a price | Compare with CDSL, then type what is missing |
| Money lent to others | It is not spending until it is written off | Mark the bank row as a loan given, and link repayments to it |
| Cash withdrawn and spent | The bank shows only the withdrawal | Treat it as a transfer to cash |

## Known gaps in the statements

- **Scapia card:** alerts only. Its PDF password changes every month, so the statements are not
  loaded. Spending on it is provisional and cannot be checked against a printed total. Fees,
  interest and refunds without an alert are missed. The bank payment is the only check.
- **Central Bank of India:** the account has no source for now.

## Matching

Start from the rules that match bond interest to bank rows. A match is suggested, and a person
confirms it.
