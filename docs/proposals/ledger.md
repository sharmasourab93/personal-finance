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

First decide what each movement of money **is**. Only then give it a category.

| Type | Example | What it gets |
|---|---|---|
| **Self transfer** | Between own accounts, or a card bill payment | No category |
| **Investment** | Bank to broker, a mutual fund, PPF or a fixed deposit | An asset |
| **Income** | Salary, interest, dividends | An income category |
| **Expense** | Card purchase, UPI payment, rent | A spending category |
| **Loan repayment** | The principal part of an instalment | The loan it lowers |
| **Refund** | Money back on a card | The category of the purchase, which it lowers |
| **Not sure** | No clear match or description | Waits for a person |

- **Not every debit is an expense.** A card bill is a bank debit, but the spending happened when the
  card was used.
- **Not every card credit has a bank row.** Refunds and cashback do not come from the bank.

A movement can have parts of different types. A loan instalment has interest, which is an expense, and
principal, which is a loan repayment.

Each movement is stored once, with two or more **lines that add up to zero**. A line adds an amount to an
own account, an asset, an outside person or a category.

| Movement | Lines |
|---|---|
| Card purchase | Card owes more, groceries go up |
| Card bill paid | Bank goes down, card owes less |
| One payment for two cards | Bank goes down once, each card owes less |
| Loan instalment | Bank goes down, loan goes down by the principal, interest goes up |
| Not sure | Bank goes down, "not sure" goes up |

Lines that do not add up to zero cannot be saved.

**Proposed tables**, in a `ledger` schema:

| Table | Holds |
|---|---|
| `movements` | Date, type, status, and the rule or person that decided it |
| `movement_lines` | Movement, account, asset or category, amount, currency and the source row it came from |
| `matches` | Suggested, confirmed and rejected links between source rows, with the rule that found them |
| `accounts` | Own accounts, cards, loans, broker cash, cash and people who owe money, with the source accounts each one covers |
| `categories` | Income and spending categories |
| `category_rules` | Patterns that map a description to a category. See [below](#learning-categories-from-descriptions). |
| `descriptions` | Every description seen so far, with its count and dates |
| `decisions` | Each choice a person made for a movement or a rule. Rows are only added. |

Account names, descriptions, rules and decisions are private. They stay in Aurora or in a private file, like
the bond rows, and never enter the repository.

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
- `descriptions` lists each cleaned description once, with its count and first and last date. It is
  where new rules come from. When the text has no name, it also keeps the UPI address.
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
| Marked by a person | Never changed by the monthly run |

The monthly report shows the total of automatic "other expense", so it cannot hide a growing cost.

### Each month

1. Add new descriptions, then match transfers, card payments, investments and income.
2. Apply the approved rules.
3. Suggest new rules: from a payee that a person marked the same way twice, and from new descriptions
   that repeat. Show each one with its matches and total, for one yes or no.
4. Ask about the few that are left, largest amount first.
5. Check the rules. A rule that a person corrects twice returns to `suggested`.

**The first run** uses every stored description, including those before 1 April 2025. They add
knowledge, but only rows in scope enter the ledger.

**Matching comes before rules.** Text can mislead: a transfer between own accounts can carry a note
such as "loan repayment".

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
| Net investment | Money invested, less money taken out |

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
| **Bank interest** | One for each bank | `INTEREST CREDIT`, `INT PD`, `INTEREST PAID` |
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

- Each investment has a direction: **money in**, **money out** or **moved**. Funding a broker is money in.
  Buying with broker cash only moves it, so it is not counted twice.
- **A sale is not income.** The cost returns as money out, and only the gain is income.
- Brokerage, stamp duty and other charges are kept apart from the amount invested.
- Interest and growth inside EPF, PPF and NPS are not new investment.
- The fund itself is the asset. The sub-category comes from the asset, not from the bank text.

### Transfers and refunds

| Type | Category | Recognised by |
|---|---|---|
| **Self transfer** | Own account | Both sides match, or the holder's own name |
| | Card payment | The card shows the same payment |
| | Cash withdrawn, cash deposited | `CASH WITHDRAWAL`, `CASH DEP` |
| | Money lent, money returned | You choose |
| **Refund** | Purchase refund | The shop's name on a card credit |
| | Cashback, reward | `CASHBACK`, `REWARD` |
| | Fuel surcharge returned | `FUEL TRXN` |

## Rules

### Evidence

1. **Never change a source row.** The ledger points to it by `source_record_id`, not by
   `transaction_hash`, which can repeat. A row without that ID, such as a salary slip or a fund
   order, is identified by its statement and `source_row_locator`.
2. **Use only rows from a `COMPLETED` statement.** Alerts stay provisional. They never enter a
   confirmed total, and Scapia is reported apart until it has another source.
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

### What each movement means

| Movement | Rule |
|---|---|
| **Own transfer** | Never income or spending. If the other side has no statement, post it to that account and mark it unverified. |
| **Card purchase** | Spending on the purchase date, not on the date of the bill |
| **Card payment** | A transfer to the card. A bill paid in parts stays as separate payments. |
| **Refund or reversal** | Lowers the category of the purchase. Without a purchase it still lowers spending. It is never income. |
| **Fees, interest and GST** | Their own categories, never part of the purchase |
| **Salary** | Post the gross pay from the slip. Split it into net pay, tax, provident fund, share plan and other deductions. The bank credit must equal the net pay. |
| **Employer contributions** | Income and an asset at the same time. They never reach the bank. |
| **Broker funding** | An investment, held as broker cash. Buying is a second movement, from broker cash to the holding. |
| **Share and fund orders** | Take the units from one source for each asset, and use CDSL only as a check. Charges get their own line. |
| **Dividends and interest** | Income before tax. Tax deducted is a separate line, and the bank credit is what is left. |
| **NPS, EPF and PPF** | A deposit is an investment. Interest or growth inside the account has no bank row. |
| **Fixed deposit** | Opening it is an investment. At maturity, the principal returns to the bank and only the interest is income. |
| **Loan** | The instalment is an outgo. Its interest is an expense and its principal is a repayment, which is not spending. A fixed amount that the bank takes on top of the schedule is a fee until it is explained. |
| **Money lent** | A transfer to that person. A repayment lowers what they owe. It is spending only when written off. |
| **Cash** | A withdrawal is a transfer to cash. Cash spending is typed by hand, and the rest stays as cash. |
| **Foreign currency** | Keep the original amount, the currency and the rate. Each currency must add up to zero through an exchange line. |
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

| Check | Compares |
|---|---|
| Movements | The lines of each movement add up to zero in each currency |
| Rows | Posted, overlapping and "not sure" rows equal the source rows |
| Card payments | Every card payment has a bank row, or is listed with the reason |
| Bank | The ledger balance equals the printed balance on each statement date |
| Card | Purchases, fees, refunds and payments explain the change in what is owed, where the statement prints it |
| Transfers | No confirmed transfer has only one side, apart from accounts without a source |
| Salary | Gross pay less deductions equals net pay and the bank credit |
| Loan | The balance equals `loan_payments` |
| Holdings | Units equal the CDSL, NPS and Vested units on the same date |

## Order of work

Each step needs its own review, a migration, synthetic tests and a check on real rows.

1. **Set up.** List the own accounts and categories, and collect the descriptions and
   suggest the first rules.
2. **Card payments** to bank debits. One bank row can pay several cards.
3. **Transfers** between own accounts.
4. **Investments and income:** broker funding, funds, bonds, NPS, EPF, PPF, fixed deposits, the share
   plan, salary, interest and dividends.
5. **What is left** is an expense, a refund or "not sure". This includes the loan, money lent, cash and
   fees.
6. **Categories** for expenses and refunds, from the approved rules.
7. **Balance check.** Open each account on 1 April 2025. The movements must explain every printed
   balance.
8. **Alerts,** with [notification matching](notification-matching.md).

Spending can be compared with the spreadsheet after step 6. It is final only after step 7.

The ledger is ready when every check passes for the period, and one month agrees with the
maintainer's spreadsheet or each difference is explained.

## Decisions to make

| Question | Suggestion |
|---|---|
| Where does it run? | A command the maintainer starts after a monthly load. No new Lambda until the rules are stable. |
| How are matches confirmed? | A review query and a private command, as with bond interest |
| Who approves the first rules? | The maintainer, once, from a list with the matches of each rule |
| Which unknown payments are small? | Below 500 rupees. Larger ones are asked about. |
| Is cashback income? | No. It lowers spending. |
| How are card instalments split? | Check first what the card statement prints |
| How does BookKeeper stay unable to change the ledger? | A separate database role for the ledger |
