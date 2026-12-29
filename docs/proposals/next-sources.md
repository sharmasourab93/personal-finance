# Next sources and the asset register

**Planned. Nothing here is built.** This page lists the work left in Phase 2B, the
sources that follow it, and what the project must hold to replace the maintainer's
finance spreadsheet. See [all proposals](README.md).

Never add amounts, holdings, account references or the spreadsheet's address here.

## Finish Phase 2B first

Written on 29 December 2026. Work in this order, and start no new source before the last
step.

- [x] Deploy the empty-week ledgers and the paced PDF scan.
- [x] Finish PDF discovery for `Market/Brokers/Zerodha/Statements` and `Market/Brokers/CDSL`.
- [x] Deploy BookKeeper again. It now reads a ledger whose table heading moved to the next
      page. Two ledgers need this.
- [ ] Redrive the extraction dead-letter queue. Two emails stopped there while the network
      was down. One is a contract note.
- [ ] Redrive the attachment dead-letter queue after the deployment. It should hold 18
      files: 13 empty-week ledgers, the two ledgers above, two files from the network
      outage, and one CDSL statement that is refused again until it is reviewed.
- [ ] Before removing the NAT instance, wait until both queues are empty.
- [ ] Account for every document: messages registered, files stored and archived, and
      documents completed, duplicate or failed.
- [ ] Run the review queries `investment_coverage.sql` and `funds_continuity.sql`.
      Explain each gap and difference.
- [ ] Decide on the reissued CDSL statement for September 2024. Its later version adds
      commission rows and changes the balances of one pledge.
- [ ] Add the Coin label to the one Coin report that is filed elsewhere, then load it.
      It may be older than the label's checkpoint.
- [ ] Fix any reader that refused a real document, and add a synthetic test for it.
- [ ] Open the pull request from `phase-2B-investments` to `dev`. Only the migrations
      have been merged so far.

## Sources, in order

| Order | Source | Take | Leave out | Settle first |
|---|---|---|---|---|
| 1 | **[NPS](nps.md)** | Contributions, units, NAV and charges for each tier and scheme | Alerts | How to fill the months that were never emailed |
| 2 | **Vested** | US trades, dividends, taxes, fees and cash | Marketing and proxy mail | How to store dollars, and which exchange rate applies on which date |
| 3 | **Wint Wealth** | Only PDFs that state bond details, interest or repayments | All other mail | Whether interest, principal and tax are printed separately |
| 4 | **EPF** | Employee and employer contributions, interest, transfers and withdrawals | - | How files arrive, because older ones may not be in Gmail |
| 5 | **[Salary records](salary.md)** | Earnings, deductions and net pay for each month | Personal and employer details | Deployment and the upload |

**Not planned:** Angel One, Paytm, INDmoney and Appreciate.

**PPF and fixed deposits need no reader of their own.** The ledger takes them from the bank
statements that are already stored. See [below](#ppf-and-fixed-deposits).

**EPF has two parts.** Load the older statements once, then add new ones as they are
issued. Files that are not in Gmail use the [private upload](#private-upload).

Each source follows the same steps:

1. Look at real samples from different years, and record the layouts without their values.
2. Agree on the fields, the identity of a document and the totals that prove it complete.
3. Add a migration only if the current tables do not fit.
4. Build the reader and its synthetic tests. Check it against real files locally.
5. Deploy BookKeeper, then the Email Reader. Add the label last.
6. Load a short period, account for every document, then load the full history.

## Private upload

Some documents are downloaded by hand and never reach Gmail. They need one small upload
route, which does not exist yet. Build it after NPS, which has missing months, and use it for EPF
and income documents too.

- Keep the files in a private folder outside the repository. Never commit a file, its name
  or a real sample.
- A local command checks each file, removes its password in memory and uploads it. It
  prints counts and reason codes only.
- Start with the [salary records](salary.md), which have no password. That design covers the S3
  folder and the event.
- Use a separate S3 prefix. Only the uploader may write to it, and only BookKeeper may
  read it.
- Store the fields that are needed. Do not store names, employee or tax numbers, bank
  accounts or the full text. Logs hold reason codes only.
- Use the same identity checks as other documents, so uploading a file twice is safe.
- Decide how long the original stays in S3 after its rows are verified.

**Decide first:** BookKeeper must not unlock files, and today only the Email Reader does.
The upload command would be a second, reviewed place that does.

## The goal: replace the spreadsheet

The spreadsheet is the maintainer's central record, and most of it is typed by hand. The
goal is to produce the same views from stored documents, and to type only what no document
provides.

| View | Can come from | State |
|---|---|---|
| Income and spending by month and category | Bank and card statements | Rows are stored. The ledger and categories are missing. |
| Income, deductions and tax | Income documents, checked against the bank credit | Planned |
| Mutual fund orders | Coin reports, checked by CDSL | Readers deployed |
| Indian shares | Contract notes and CDSL | Readers deployed |
| Bonds, including gold bonds | Typed by hand. CDSL checks the units, and bank statements show the interest. | Migration `0022` built, not applied |
| US shares and funds | Vested | Planned |
| Employer share plan | Typed by hand, checked by the salary slips | Migration `0024` built, not applied |
| NPS | Its statements | Live on `dev` |
| EPF and PPF | Typed by hand for now, checked by salary slips and bank statements | Migration `0023` built, not applied. Statement readers can follow. |
| Fixed deposits | Bank statements, through the ledger | Rows are stored. The ledger is missing. |
| Loans: principal, interest and balance | Lender schedules | No reader. Bank statements show only the payment. |
| Physical gold and silver | Typed by hand | Tables on `dev` |
| Other physical assets | Typed by hand | Needs an asset register |
| Goals, targets and assumptions | Typed by hand | Needs a small settings table |
| Net worth, allocation and gains | All of the above, with prices | Needs the register, prices and ledger |

## Asset register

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

**Avoid counting twice.** CDSL can report holdings that Coin, contract notes or Wint Wealth
also report. For each asset, choose one source for units and use the others as checks.

## Order after the sources

1. **Asset register and manual entries.**
2. **Ledger:** link transfers, card payments, refunds and broker funding. Spending totals
   are wrong without it. See the [data model](../data-model.md#planned-ledger).
   It also covers PPF, fixed deposits, and the link from each income document to its bank credit.
3. **Prices and positions.**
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

- Do documents exist for the employer share plan?
- Do the stored bank statements show PPF interest and deposit renewals?
- Which date should convert dollars to rupees: the trade, the settlement or the month end?
- How far back should spending go? The spreadsheet has yearly sections.
- Where will the views live: a dashboard, or a spreadsheet filled from the database?
