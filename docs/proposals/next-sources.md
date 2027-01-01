# Sources and the asset register

**Mostly built.** This page lists the sources, the checks of the source phase, and what the project must hold to replace the
maintainer's finance spreadsheet. See [all proposals](README.md).

Never add amounts, holdings, account references or the spreadsheet's address here.

## Checks of the source phase

**A list from 30 December 2026.** The ledger started on 31 December, before every point was closed. A point without a tick is
not confirmed, and that does not mean that it failed. The [source checks](../data-model.md#6-source-checks) show the current
state.

- [ ] Redrive both dead-letter queues before their messages expire, 14 days after they
      arrived. The attachment queue also holds failed salary files. The extraction queue
      held two emails, and one is a contract note.
- [ ] Before removing the NAT instance, wait until both queues are empty.
- [ ] Account for every document: messages registered, files stored and archived, and
      documents completed, duplicate or failed.
- [ ] Run the review queries and explain each gap and difference:
      `bank_card_coverage.sql`, `investment_coverage.sql`, `funds_continuity.sql`,
      `pension_coverage.sql` and `salary_coverage.sql`.
- [ ] Remove the extra slip from any month that has two different salary slips. Its pay is
      counted twice.
- [ ] Decide on the reissued CDSL statement for September 2024. Its later version adds
      commission rows and changes the balances of one pledge.
- [ ] Add the Coin label to the one Coin report that is filed elsewhere, then load it.
      It may be older than the label's checkpoint.
- [ ] Fix any reader that refused a real document, and add a synthetic test for it.
- [x] Deploy the Email Reader fix for SBI Card statements, and update the HDFC Bank password.
- [x] Deploy migrations 0026 and 0027, and load the loan schedule and the holding changes.
- [x] Deploy the BookKeeper fixes for overdrawn HDFC balances and the fourth ICICI card font.
- [ ] Redrive the attachment queue, so that BookKeeper reads those statements again. Then link the
      remaining loan payment. Do this before the data tests.
- [x] Release [Vested](#vested) and compare it with the maintainer's records.

Only the current and the previous financial year hold up the ledger. Older gaps, such as the
Bank of Baroda statements of 2024, can stay. So can months that a bank never emailed, and the
cost of older mutual funds.

### Data tests

The last step of the source phase. Record only counts and reasons here, never values.

**Parity: does the database hold what the documents say?**

- [ ] Every stored file is completed, a duplicate, or failed for a known reason.
- [ ] Every conflict has been reviewed by a person.
- [ ] Bank, card, NPS and salary totals agree with a sample of real documents. Pick one from each
      layout.
- [ ] Hand-typed rows agree with the spreadsheet: bonds, metals, EPF, PPF, the share plan, the loan
      and opening shares. CDSL and Vested are already verified.

**Validation: do the records agree with each other?**

The [source checks](../data-model.md#6-source-checks) answer the balance, card payment, salary and
missing month questions. Every line must be `OK`, `INFO` or `WAITING`.

- [ ] The closing balance of each bank statement equals the opening balance of the next.
- [ ] Each running balance follows from the row before it.
- [ ] Each card payment appears in both the bank and the card. A card without statements for some
      months must also have no payments in them.
- [ ] The net pay of each slip equals one bank credit.
- [ ] Bond, PPF, loan and US deposit links point to the right bank rows.
- [ ] Every query listed above has been run, and each gap is explained.

**Quality: is each row usable?**

- [ ] No statement or period is counted twice, and overlapping rows are listed.
- [ ] Dates fall inside the statement period.
- [ ] No amount is zero without a reason, and no direction is `unknown`.
- [ ] Each account maps to one own account, including replaced cards.

**The source phase is complete when** every test passes, or its difference is written down as a known
gap. Then continue with the [ledger](ledger.md).

## Sources

| Source | State |
|---|---|
| Zerodha, Coin and CDSL | Live on `dev` |
| [NPS](nps.md) | Live on `dev`. Some months were never emailed. |
| [Salary slips](salary.md) | Live on `dev` |
| Physical gold and silver | Typed by hand and loaded |
| Gold bonds and corporate bonds | Typed by hand and loaded |
| EPF, PPF and the employer share plan | Typed by hand and loaded. EPF was compared with its passbooks. |
| Older purchases and sales of funds and shares | Typed by hand and loaded |
| [Vested](#vested) | Live on `dev`. The yearly tax files are a later phase. |
| Scapia card | Alerts only. Its PDF password changes every month. |

**Not planned:** Wint Wealth, Angel One, Paytm, INDmoney and Appreciate. Wint Wealth is not
needed, because the bonds are already recorded and their interest is matched to bank rows.

Readers for EPF passbooks and PPF statements can follow later.

A new source follows these steps:

1. Look at real samples from different years, and record the layouts without their values.
2. Agree on the fields, the identity of a document and the totals that prove it complete.
3. Add a migration only if the current tables do not fit.
4. Build the reader and its synthetic tests. Check it against real files locally.
5. Deploy BookKeeper, then the Email Reader. Add the label last.
6. Load a short period, account for every document, then load the full history.

## Vested

**Live on `dev`.** Vested sends no regular account statement by email.
It sends an email for each event, and tax files once a year.

| Source | Gives | Limits |
|---|---|---|
| Buy or sell order email | Fund, units, price, amount and time | None found |
| Recurring order email | One table for several orders | Can say "and 1 others" and leave that order out. Some months have no email. |
| Dividend email | Fund, amount and date | The amount is before US tax. Some dividends have no email. |
| Deposit email | Dollar amount | One deposit has only a bank approval email |
| Yearly tax files (Excel and PDF) | Sales, dividends with tax, interest, lending income and the rupee rate of each | No purchases, units held or cash balance |

**How it works:**

- One table, `us_transactions`, holds every movement in dollars. The
  [data model](../data-model.md#22-investments-pension-and-salary) describes it.
- The emails use the same route as the Coin reports. The Email Reader exports only the printed
  cells, and BookKeeper checks them. A recurring email that leaves out an order is refused.
- Emails received before 1 April 2025 are excluded, because they leave out orders and round the
  units. Those rows are typed by hand and loaded once from a private file.
- Tax, interest, lending income and dividends without an email are typed from the yearly files.
  Excel files have no reader.
- For rupee values, use the rate in the yearly files for tax. Current value needs a daily rate
  later.

**To release to another environment, follow this order:**

1. Deploy migration 0025, then BookKeeper, then the Email Reader.
2. Load the private rows.
3. Fix the Gmail filter. Some recent Vested emails do not have the label, and discovery would
   miss them.
4. Add the label to the password configuration without a password, then enable the
   `Market/Brokers/Vested` label row last, and run discovery.
5. Run the [review queries](../../personal_finance/data-auto-deploy/review/us_transactions.sql),
   and compare the units and cash with the Vested app.

**Later phase:** read the yearly tax files, do the tax work and check the stored rows against
them.

**Every year until then:** type in the tax, interest, lending income and missing dividends from the new tax
file. Until then, cash is an estimate.

## Private upload

Some documents are downloaded by hand and never reach Gmail. A local command checks and
uploads them. It exists for [salary slips](salary.md) only, and other documents can reuse
it.

- Keep the files in a private folder outside the repository. Never commit a file, its name
  or a real sample.
- Print counts and reason codes only.
- Use a separate S3 prefix. Only the uploader may write to it, and only BookKeeper may
  read it.
- Store the fields that are needed. Do not store names, employee or tax numbers, bank
  accounts or the full text. Logs hold reason codes only.
- Use the same identity checks as other documents, so uploading a file twice is safe.
- Decide how long the original stays in S3 after its rows are verified.

**Decide before adding files with a password:** BookKeeper must not unlock files, and today
only the Email Reader does. The upload command would be a second, reviewed place that does.

## The goal: replace the spreadsheet

The spreadsheet is the maintainer's central record, and most of it is typed by hand. The
goal is to produce the same views from stored documents, and to type only what no document
provides.

| View | Can come from | State |
|---|---|---|
| Income and spending by month and category | Bank and card statements | In the ledger |
| Income, deductions and tax | Salary slips, checked against the bank credit | Live on `dev`. The ledger links them to the bank credit. |
| Mutual fund orders | Coin reports, checked by CDSL | Live on `dev` |
| Indian shares | Contract notes and CDSL | Live on `dev` |
| Bonds, including gold bonds | Typed by hand. CDSL checks the units, and bank statements show the interest. | Loaded on `dev` |
| US shares and funds | Vested | [Live on `dev`](#vested) |
| Employer share plan | Typed by hand, checked by the salary slips | Loaded on `dev` |
| NPS | Its statements | Live on `dev` |
| EPF and PPF | Typed by hand for now, checked by salary slips and bank statements | Loaded on `dev`. Statement readers can follow. |
| Fixed deposits | Bank statements, through the ledger | In the ledger |
| Loans: principal, interest and balance | Lender schedule, loaded once | Loaded on `dev`. Bank statements show only the payment. |
| Physical gold and silver | Typed by hand | Loaded on `dev` |
| Other physical assets | Typed by hand | Can be added to the register. None is typed yet. |
| Goals, targets and assumptions | Typed by hand | Needs a small settings table |
| Net worth, allocation and gains | All of the above, with prices | [Gains](investment-gains.md) are calculated. Net worth needs prices. |

## Asset register

**Built as `ledger.assets` and `ledger.asset_entries`,** apart from prices. The ledger plan describes
[how an asset is found](ledger.md#assets-and-their-payments).

Documents name the same asset in different ways. The register gives each one a single
identity, so that its records can be added up. It needs four parts:

- **Assets:** name, ISIN or other code, currency, class, sub-class and purpose. A person
  assigns the class and purpose. They are never guessed from a name.
- **Manual entries:** assets that have no statement, with a date, quantity, cost and note.
  A correction adds a new entry and keeps the old one.
- **Prices:** NAVs, share prices, metal rates and exchange rates, each with its date and
  source. A missing price is shown as missing, never as zero.
- **Positions:** units held on a date, calculated from the records and compared with the
  units that a statement prints.

**Avoid counting twice.** CDSL can report holdings that Coin, contract notes or the bond
table also report. For each asset, choose one source for units and use the others as checks.

## Order after the sources

1. **Asset register and manual entries.** Done.
2. **Ledger.** Done. It links transfers, card payments, refunds and broker funding. Spending totals
   are wrong without it. See the [data model](../data-model.md#1-layers).
   It also covers PPF, fixed deposits, and the link from each income document to its bank credit.
   The [ledger plan](ledger.md#rules) has the rules.
3. **Prices and positions.** They wait for the [dashboard](future-proposals.md#prices-and-net-worth).
4. **Views** that match the spreadsheet. Run both side by side, and stop typing into a
   section only after it agrees for several months.

### PPF and fixed deposits

A payment into PPF or a deposit is a transfer to an asset, not spending. A maturity or
withdrawal is a transfer back, and only the interest is income. The ledger builds each
balance from these rows.

Bank statements may not show everything. Check these on real rows first:

- PPF interest is added once a year inside the PPF account. If no stored statement shows
  it, enter it by hand from the passbook.
- A deposit that renews itself may leave no row in the savings account.
- The interest rate and maturity date may not be printed. Record them in the register.

## Open questions

- Do the stored bank statements show PPF interest and deposit renewals?
- Which date should convert dollars to rupees: the trade, the settlement or the month end?
- How far back should spending go? The spreadsheet has yearly sections.
- Where will the views live: a dashboard, or a spreadsheet filled from the database?
