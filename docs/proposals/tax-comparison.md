# Tax comparison

**Proposed.** Nothing is built. It uses the [investment gains](investment-gains.md), which must be calculated first. See
[all proposals](README.md).

Never add amounts, names, account references or holdings here. The examples are made up.

**Contents:** [goal](#goal), [the three columns](#the-three-columns), [how it runs](#how-it-runs),
[the workbook](#the-workbook), [draft tax](#draft-tax), [privacy](#privacy), [plan](#plan-point-by-point),
[limits](#limits) and [decisions](#decisions).

## Goal

Once a year, put three independent answers next to each other, explain each difference, and hand the result to a tax
adviser:

1. **Ours:** the gains that we calculated, with the proof of each sale.
2. **Reports:** the capital gains statements of the brokers and registrars.
3. **AIS:** the Annual Information Statement of the tax department.

**The system compares and explains. The adviser decides the tax.** No column is corrected to fit another one.

## The three columns

An example with made-up numbers:

| Sale or total | | Ours | Report | AIS | Difference | Reason |
|---|---|---|---|---|---|---|
| Example fund, 120 units | Received | 1,559.98 | 1,560.00 | 1,560.00 | 0.02 | `tax_not_deducted` |
| | Cost | 1,240.00 | 1,240.00 | not given | | |
| | Gain | 319.98 | 320.00 | not given | 0.02 | `tax_not_deducted` |
| Example share, 10 units | Received | 500.00 | 500.00 | missing | 500.00 | **open** |

- Each line compares units, sale date, money received, cost, gain and the days held.
- **Each column has its own weakness.** A broker may not know the cost of units that came from another account. An
  [adviser's guide](https://www.profitguruonline.com/learn/taxation/ais-tis-and-mf-gains) says that the AIS shows the
  sale value of a fund, but no gain. So an empty cell says `not given`, and never zero.
- **The securities tax is added back before the comparison.** It lowers our gain in money, but not the taxable gain.
- The comparison starts with single sales. Where a document has only totals, it compares totals.

| Status of a line | Meaning |
|---|---|
| `AGREES` | Every column that has a value is equal within 0.01 rupees |
| `EXPLAINED` | They differ, for a reason from the fixed list of the [gains design](investment-gains.md#comparison-with-outside-reports) |
| `OPEN` | They differ, and nobody knows why. A person or the adviser must look. |
| `ONE SOURCE` | Only one column has the sale |

A sale that is only in the AIS or a report matters most, because it means that our records miss something.

## How it runs

It is **not driven by events**. Documents arrive a few times a year, and a person must look at the result anyway.

1. A person uploads the documents of a year to the `tax/` folder of that year in S3, which exists already.
2. A person starts the Lambda with the year. Nothing else can start it.
3. It reads the documents. One reader for each layout stops when it does not know a row, or when a total does not match.
4. It compares them with the last gain calculation, and saves the workbook in S3.
5. The person and the adviser go through the open lines. After an answer or a new document, the person starts it again.

The same code runs as a command on a computer. It is built that way first, because this needs no new infrastructure. The
Lambda then only adds the start button.

| Part | Choice | Why |
|---|---|---|
| Trigger | None. A person starts it. | No queue, no retries and no alarm are needed |
| Aurora | Reads the gains, and writes only the rows of the documents | The calculation is never changed from here |
| S3 | Reads `tax/`, writes only to a folder for results | A document is never changed or deleted |
| Result | A new version for each run, with the number of the calculation | The adviser can see what changed since the last version |

`ledger.outside_gains` holds one total for each asset and report. Single sales, dates and the split by days held need a
new table, in a migration of its own. Its columns are decided after real documents were seen.

## The workbook

One Excel file for each year, which the adviser can use without any access to the system:

| Sheet | Shows |
|---|---|
| Summary | The three columns for each kind: equity funds, other funds, shares, bonds, gold bonds and US shares |
| Sales | Each sale with its three columns, status and reason |
| Purchases behind a sale | Which purchase each sale used, its cost, both dates and the days held |
| Open points | Every `OPEN` and `ONE SOURCE` line, with a free column for the answer of the adviser |
| Draft tax | The estimate below, with the rule behind each number |
| Sources | Each document, its date, its totals, and which were missing |

## Draft tax

The workbook can estimate the tax, but it is always marked as a **draft**:

- **Rules are data, not code.** Each rule has the year, the kind of asset, the days held, the rate, the exemption, a link
  to its source, and whether the adviser has confirmed it.
- **Each year keeps its own rules.** The Income-tax Act, 2025 applies
  [from 1 April 2026](https://www.incometaxindia.gov.in/documents/d/guest/press-release-income-tax-act-2025-comes-into-force-from-01-april-2026-pdf).
  So FY2025-26 and FY2026-27 need separate rules, even where a rate is the same.
- **A rule that is not confirmed gives no final number.** The line shows the gain and asks the adviser.
- The adviser's conclusion is stored next to the draft, and never replaces our calculation.

The adviser decides at least these points: the tax kind of each fund, losses of earlier years, gold bonds that were bought
on the exchange, interest inside a bond price, foreign shares and their exchange rate, and which year a sale on 31 March
belongs to.

## Privacy

- The documents hold tax numbers and account numbers. The database stores neither. The workbook shows accounts only by
  their short name.
- Logs hold counts and fixed codes only.
- A password of a document is never stored in code, logs or the database.
- The Lambda sends nothing. A person gives the workbook to the adviser.

## Plan, point by point

| # | Work | Who | Passed when |
|---|---|---|---|
| 1 | Save the gains of both years | Approval | No sale is without a gain |
| 2 | Download the reports and the AIS of FY2025-26 | Person | One for each broker and registrar |
| 3 | Look at each layout, and choose the columns of the new table | Code | Every total of every document can be stored |
| 4 | The readers, tested with made-up documents | Code | Each one gives the printed totals, and stops at an unknown row |
| 5 | The comparison, as a command | Code | Every line has a status |
| 6 | The workbook | Code | The adviser can follow a number back to its source |
| 7 | Go through FY2025-26 with the adviser | Person | No line is `OPEN` |
| 8 | The rules and the draft tax | Code, then adviser | Each rule that is used is confirmed |
| 9 | The Lambda | Code | It gives the same workbook as the command |
| 10 | FY2026-27, after the March statements | Person | The same list, in April 2027 |

[A guide to the AIS](https://bcasonline.org/wp-content/uploads/2023/05/Annual-Information-StatementAIS.pdf) says that it can
be downloaded as PDF, JSON and CSV. A JSON or CSV file is safer to read than a PDF, if it can be opened.

## Limits

- **Three columns that agree can still be wrong**, when they use the same wrong source. The proof of each sale says where
  our number comes from.
- **The AIS can change** after it was downloaded, so the workbook shows its date.
- **Only capital gains are compared at first.** The AIS can also be compared with our interest, dividends, salary and
  deducted tax later. The ledger has most of them already.
- **Trades within one day, futures and options** are not capital gains in our calculation. If a year has any, they are
  listed for the adviser without a result.
- This is not tax advice, and it files nothing.

## Decisions

| # | Question | Proposed answer |
|---|---|---|
| 1 | Who decides the tax? | The adviser. The system only drafts. |
| 2 | Lambda or command first? | The command. The Lambda follows when one year was compared completely. |
| 3 | Which format does the adviser get? | One Excel file for each year |
| 4 | Which year is first? | FY2025-26, because it has ended |
| 5 | Is a draft tax shown before the adviser confirmed the rules? | Only the gains, without a tax number |
