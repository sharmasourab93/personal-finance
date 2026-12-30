# Ledger

**In progress.** All the tables are written in migrations `ledger/0030` to `0050`. Nothing fills them yet.
The source layer says what each statement printed. The ledger says what it
meant, so that money moved between your own accounts is never counted as spending or income. The
[data model](../data-model.md#planned-ledger) explains why it is needed. See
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
| Cash withdrawn and spent | The bank shows only the withdrawal | The ledger adds the withdrawal to `cash_transactions`. A person types what was bought. |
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
| **Redemption** | Money that comes back from an investment | The asset it leaves |
| **Withdrawal** | Cash taken from a bank account | Nothing yet. The cash is spent later. |
| **Deposit** | Cash paid into a bank account. Not a fixed deposit. | No category |
| **Transfer** | Money lent to or borrowed from other people | The person |
| **Income** | Salary, interest, dividends | An income category |
| **Expense** | Card purchase, UPI payment, rent | A spending category |
| **Loan repayment** | The principal part of an instalment | The loan it lowers |
| **Refund** | Money back on a card | The category of the purchase, which it lowers |
| **Other** | Decided, but no other type fits, such as a payment that failed and came back | No category |
| **Not sure** | No clear match or description | A likely type, and waits for a person |

- **Not every debit is an expense.** A card bill is a bank debit, but the spending happened when the
  card was used.
- **Not every card credit has a bank row.** Refunds and cashback do not come from the bank.

One payment can have parts of different types. A loan instalment has interest, which is an expense, and
principal, which is a loan repayment. It is split into parts that add up to the payment.

**Tables**, in a `ledger` schema:

| Table | Holds | Status |
|---|---|---|
| `categories` | Every type, category and sub-category | Written |
| `category_rules` | Patterns that map a description to a category | Written |
| `cash_transactions` | Cash withdrawn, deposited, spent and received | Written |
| `transactions` | Each bank, card, alert and cash transaction, with its category | Written |
| `decisions` | Every change of a category or a rule, with the old and new value. Rows are only added. | Written |
| `fixed_deposits` | Money put into fixed deposits, and what came back | Written |
| `accounts` | Own bank accounts and cards, with the balance on 1 April 2025 | Written |
| `assets` | Each thing that is owned, such as a fund, gold or PPF | Written |
| `asset_entries` | Each time that an asset goes up or down | Written |
| `dues` | Each person or loan that owes money or is owed money | Written |
| `links` | Which payment belongs to which card bill, transfer, asset or due | Written |

Descriptions, rules, decisions, accounts, assets, dues and links are private. They stay in Aurora or in a private file, like the
bond rows, and never enter the repository.

### Payments and assets

Buying an asset has two sides. The **money** that was paid is in `transactions`. The **asset** that was
received is in `asset_entries`. A row in `links` joins them, so the event is counted once.

| Table | Question | Example |
|---|---|---|
| `assets` | What is owned? | Gold |
| `asset_entries` | When did it go up or down? | 5 grams more on a date |
| `links` | Which payment paid for it? | The payment to the jeweller |

There are three ways to pay for an asset:

| Paid from | Assets | How it is linked |
|---|---|---|
| Bank, card or cash | Funds, PPF, bonds, metals, fixed deposits, US deposits | To the payment. One purchase can have several payments, and one payment several purchases. |
| Salary or employer | EPF, NPS, employer shares | To the salary slip. No payment exists, so the entry says who paid. |
| Money already invested | Shares through the broker, US shares | The bank payment links to the deposit. Buying shares then turns that cash into shares. |

- Interest and growth inside EPF, PPF and NPS have no payment. They only raise the asset.
- `links` also joins two transactions: a card bill to its bank payment, and both sides of a transfer. Each
  link is suggested, confirmed or rejected, and says how it was found.
- Four source tables already have a `bank_record_id`: bonds, PPF, loan payments and US deposits. `links`
  starts from them.
- The value today also needs prices, which belong to the analytics layer.

### Receivables and liabilities

A **receivable** is money that others owe. A **liability** is money that is owed to others.

| Case | Where the balance comes from |
|---|---|
| Money lent, or a deposit paid | `dues`: what was given, less what came back |
| Money borrowed | `dues`: what was received, less what was repaid |
| Loan | `dues`, checked against `loan_payments` |
| Card bill | `accounts`: purchases and fees, less payments and refunds. A card has no row in `dues`. |

- **The balance is never typed.** Only the amount owed at the start is. Linked payments change it.
- Lending and getting money back are transfers. They are not spending or income. `analytics.v_breakdown` leaves out
  whatever is linked to a due, even if its category still says expense.
- **A shared bill has two parts:** the own share is an expense, and the rest is lent.
- **Money that is not returned stays pending,** and `v_dues` shows it as owed. It is not an expense, however
  long it takes. Only when a person gives up on it and marks it as written off, `v_written_off` finds
  the part that never came back, and the breakdown counts it as a miscellaneous expense in the month it was
  paid. An amount owed since before the ledger is not counted.
- **A loan instalment has parts too.** Only the principal is linked to the loan.
- **A payment is linked by its `transaction_id`.** Bank, card and cash rows all have one in `transactions`, so
  one person can have bank and cash payments together.
- The bank shows only a name, so a person marks the first payment as lent. Later links are suggested, and a
  person confirms them.

**Net worth** is the accounts, the cash in hand, the assets and the receivables, less the liabilities. It needs
prices, so it is calculated in the analytics layer.

### Fields

**`categories`**

| Field | Meaning |
|---|---|
| `category_id` | Primary key |
| `type` | One of the 11 types above. "Not sure" is a status, not a type. |
| `category`, `sub_category` | From the [category list](#category-list). Unique together with the type. |
| `needs_match` | Whether another side must be found |
| `is_active` | A category is retired, never deleted |

**`category_rules`**

| Field | Meaning |
|---|---|
| `rule_id` | Primary key |
| `pattern` | Regular expression, compared with letters only |
| `statement_type`, `direction` | Bank, card or cash, debit or credit. Empty means all. |
| `min_amount`, `max_amount` | Optional limits |
| `category_id` | Foreign key to `categories`. Empty means always ask. |
| `priority` | Which rule is tried first |
| `state` | `suggested`, `approved` or `retired` |

**`transactions`**

| Field | Meaning |
|---|---|
| `transaction_id` | Primary key |
| `source_record_id` | Foreign key to the statement row. Empty while only an alert exists. |
| `notification_id` | Foreign key to the alert. Empty when there was none. |
| `cash_id` | Foreign key to cash that was spent or received. Then the two fields above are empty. |
| `part_no`, `amount` | One part, or more when a bill or instalment is split. The parts equal the source amount. |
| `transaction_date`, `direction`, `currency` | From the statement, or from the alert until it arrives |
| `description` | The text that the category was based on |
| `category_id` | Foreign key to `categories`. A row that is not sure gets a [likely type](#when-no-rule-matches). |
| `status` | `not_sure`, `suggested` or `confirmed` |
| `decided_by` | `rule`, `match`, `person` or `automatic` |
| `rule_id` | Foreign key to the rule that was used |
| `reason` | Why it has this category, in words |
| `replaced_by` | The row that took over, when an alert and its statement row were saved apart. A replaced row is kept but never counted. |
| `note`, `updated_at` | A person's comment, and the last change |

**`cash_transactions`**

| Field | Meaning |
|---|---|
| `cash_id` | Primary key |
| `transaction_date`, `amount`, `description` | Typed by hand, or from the bank row |
| `kind` | `counted`, `withdrawal`, `deposit`, `spent` or `received` |
| `direction` | Follows from `kind` |
| `source_record_id`, `notification_id` | The bank row or alert of a withdrawal or deposit. Empty for the other kinds. |
| `note` | A person's comment |

- A row has a statement row, an alert, or both. A cash row has only `cash_id`. Each can be used once for
  each part.
- A linked source row cannot be deleted. `book_keeper.reconcile` deletes rows, so it must first handle
  the link.
- The list of all descriptions, with counts and dates, is a view.
- Triggers write `decisions`, so a change made by hand is recorded too. For a rule, every field is recorded.
- **To join two rows later,** set `replaced_by` on the row that goes, then give its source to the row that
  stays. Confirmed links must move first.
- An amount cannot be lower than the confirmed links that use it. When a statement corrects an amount, the
  job must report this and not skip it.
- The type of a category cannot change once it is used.
- The database does not check that the parts of a split add up. The monthly job must.

### Fields of accounts, deposits, assets, dues and links

**`fixed_deposits`**: one list for each bank, like the cash list

| Field | Meaning |
|---|---|
| `fd_entry_id` | Primary key |
| `institution_code`, `transaction_date`, `amount` | The bank, the day and the amount |
| `kind` | `opening`, typed once for each bank, `placed` or `returned` |
| `for_emergency` | Whether the money is set aside for emergencies. Each bank has one total for each. |
| `interest_rate` | Percent a year, when it is known |
| `interest` | The part of a returned amount that is income. Typed by hand. Empty means unknown. |
| `source_record_id`, `notification_id` | The bank row or alert. Empty only for `opening`. |
| `note` | A person's comment |

- **A fixed deposit is an investment.** Money that comes back is a redemption, and only its interest is income.
- The bank rows do not say which deposit was closed, so the table follows the total of each bank.
- Banks word a deposit differently. Some rows say sweep, and others only name the account that was funded.
- A row must agree with the bank row on the bank, the direction and the amount. Cash rows are checked too.
- While interest is unknown, the total in deposits is too low. The view marks it as not exact.

**`accounts`**: one row for each own bank account and card

| Field | Meaning |
|---|---|
| `account_id` | Primary key |
| `name` | A short name. Unique. |
| `kind` | `bank` or `card` |
| `institution_code` | Joins the account to its transactions. Unique, and empty for an account without a source. |
| `opening_balance`, `opening_date` | The balance on 1 April 2025. For a card, what was owed. Empty means unknown, not zero. |
| `is_active`, `note` | A closed account is kept |

One `institution_code` is one account today. Card numbers that share a statement are one account.

**`assets`**: one row for each thing that is owned

| Field | Meaning |
|---|---|
| `asset_id` | Primary key |
| `name` | A short name. Unique. |
| `category_id` | Foreign key to an investment category, such as gold or large cap funds |
| `identifiers` | How the sources name it: ISIN, symbol, fund name or bond code. A name belongs to one asset only. |
| `unit` | `units`, `grams` or `money`. EPF, PPF, broker cash and US cash are counted in money. |
| `currency` | Rupees or dollars |
| `purpose` | Why it is held, such as growth or short term savings |
| `price_code` | The code that a price source uses |
| `expense_ratio` | Percent a year |
| `is_active`, `note` | A sold asset is kept |

Gold of a different purity is a different asset. Fixed deposits are in their own table. Futures and options are not assets. Their result is trading
income.

**`asset_entries`**: one row each time that an asset goes up or down

| Field | Meaning |
|---|---|
| `entry_id` | Primary key |
| `asset_id` | Foreign key to `assets` |
| `entry_date` | The date in the source |
| `kind` | `opening`, `buy`, `sell`, `deposit`, `withdrawal`, `interest`, `charge` or `change`, such as a split |
| `units` | Above zero when the asset goes up, below zero when it goes down |
| `amount` | What was paid or received, in the currency of the asset. Empty when it is unknown, such as for inherited gold. |
| `charges` | Stamp duty, brokerage and other costs, apart from the amount |
| `exchange_rate` | Rupees for one unit of a foreign currency |
| `paid_from` | `payment`, `salary`, `employer`, `invested cash` or `nothing`. Only `payment` needs a link. |
| `source_table`, `source_key`, `part_no` | The source row. Unique together, so nothing is added twice. Empty when it was typed by hand. |
| `note` | A person's comment |

The source tables have different keys, so the database cannot check `source_key`. The monthly job must check
that each source row still exists.

**`dues`**: one row for each person or loan

| Field | Meaning |
|---|---|
| `due_id` | Primary key |
| `name` | A short name. Unique. |
| `kind` | `lent`, `deposit paid`, `borrowed` or `loan`. The first two are receivables. |
| `opening_balance`, `opening_date` | What was owed at the start. Zero for a new one. |
| `status` | `pending`, `closed` or `written off` |
| `note` | A person's comment |

Its migration also adds the categories for a deposit paid and a deposit returned.

**`links`**: joins a payment to what it was for

| Field | Meaning |
|---|---|
| `link_id` | Primary key |
| `transaction_id` | Foreign key to the payment |
| `other_transaction_id`, `account_id`, `entry_id`, `due_id` | The other side. Exactly one is filled. |
| `amount` | How much of the payment this link uses |
| `status` | `suggested`, `confirmed` or `rejected` |
| `found_by`, `reason` | `match` or `person`, and why |
| `created_at`, `updated_at` | When it was added and last changed |

| Filled field | Used for |
|---|---|
| `other_transaction_id` | A card bill and its bank payment, both sides of a transfer, or a refund and its purchase |
| `account_id` | A transfer to an own account that has no statements |
| `entry_id` | A payment for an asset, or money from a sale |
| `due_id` | Money lent, returned, borrowed or repaid |

- One payment can have several links, and so can the other side. The confirmed links of a payment never add up
  to more than the payment.
- A rejected link is kept, so it is not suggested again. The same two sides are linked only once.

**Views**

| View | Shows |
|---|---|
| `v_bank_balances` | The balance that each bank printed last. Needs only the source rows. |
| `v_account_balances` | The balance of each account, next to the balance that the bank printed |
| `v_fixed_deposits` | The total in deposits after each row |
| `v_dues` | What each person or loan still owes, or is owed |
| `v_written_off` | The part of each payment that a person has given up on |
| `v_due_payments` | The payments behind each due, with the bank, card or cash row of each one |

## Alerts and statements

An alert arrives first and is provisional. The statement arrives later and is final. **Both describe one
transaction, so they share one row.**

| Situation | `notification_id` | `source_record_id` | Counted as |
|---|---|---|---|
| Alert only | Yes | Empty | Provisional |
| Alert, then statement | Yes | Yes | Final, once |
| Statement only | Empty | Yes | Final |
| Alert missing from a statement that covers its date | Yes | Empty | Not counted. Goes to review. |

When the statement arrives, the row gets its `source_record_id`. The amount, date and description are
updated from the statement. **The category stays,** also when a person chose it.

**How an alert finds its row**

1. The same bank or card, currency, direction and amount.
2. The same reference number, when both have it. Different numbers do not reject a match, because one bank
   prints different numbers in its alerts and its statements.
3. Otherwise the only candidate within 3 days.
4. With several candidates, the only one on the same day.
5. Otherwise a person decides. One statement row can take only one alert.

In a read-only test on alerts since 1 April 2025, steps 1, 3 and 4 found one candidate for about 90%.
A second test, in which each row could be used once, linked 89%. The links still need a check by hand.

- **Provisional and final totals are shown apart.** A provisional amount never enters a final total.
- **Accounts with alerts only** stay provisional, such as the Scapia card.
- **An alert may never become final,** for example after a declined payment or a changed amount.
- The link is stored only in the ledger. `source` stays read-only for this job.

## The monthly job

A **Ledger Lambda** adds and categorises the rows. It is separate from BookKeeper, and its database role can
read `source` and write only to `ledger`.

| Order | Step |
|---|---|
| 1 | Add statement rows and alerts that are not in `transactions` yet |
| 2 | Join each alert with its statement row |
| 3 | Find cash withdrawals and deposits, and add them to `cash_transactions`. Do the same for `fixed_deposits`. |
| 4 | Add the cash that was spent or received to `transactions` |
| 5 | Match card payments, transfers, investments and income |
| 6 | Apply the approved rules to the rest, then the [likely type](#when-no-rule-matches) |
| 7 | Check the balances, suggest new rules and list what a person must decide |

- **When:** on the 15th at 06:00 India time. Statements are collected on the 14th, and the
  [monthly report](monthly-quality-report.md) follows at 09:00.
- **It is safe to repeat.** A second run adds nothing twice and never changes a person's choice.
- **It saves everything or nothing.** A failed run leaves the ledger as it was.
- **First by hand.** The Lambda is built with its schedule turned off, and is started by hand until two
  months are correct.
- Alerts are also collected only once a month. To see provisional spending during the month, both the alert
  collection and this job must run more often.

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
- A view lists each cleaned description once, with its count and first and last date. It is where new
  rules come from. When the text has no name, it also shows the UPI address.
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

1. Add new transactions, then match transfers, card payments, investments and income.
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
| Net investment | Investments less redemptions |
| Not in any total | Withdrawals, deposits, transfers and self transfers. Other is shown apart. |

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
| | Cash not recorded | Cash that was withdrawn and spent without a note |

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
| **Bank interest** | Savings account. The transaction shows the bank. | `INTEREST CREDIT`, `INT PD`, `INTEREST PAID` |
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

- Funding a broker is the investment. Buying with broker cash only moves it, so it is not counted twice.
- **A redemption is not income.** It has the same categories as the investment. Matching splits the amount
  into the cost, which is the redemption, and the gain, which is income.
- Brokerage, stamp duty and other charges are kept apart from the amount invested.
- Interest and growth inside EPF, PPF and NPS are not new investment.
- The fund itself is the asset. The sub-category comes from the asset, not from the bank text.

### When no rule matches

Matching runs first, so transfers between own accounts are already gone. Each row that is left gets a likely
type, and its status stays `not_sure` until a person or a new rule decides:

| Row | Likely type | Sub-category |
|---|---|---|
| Any debit below 500 rupees | Expense | Automatic other expense. Its status is `suggested`. |
| Card debit of 500 or more | Expense | Not sure |
| Bank debit from 500 to below 5,000 | Expense | Not sure |
| Bank debit of 5,000 or more | Other | Money out. It is often a transfer, an investment or a loan. |
| Card credit | Refund | Not sure |
| Bank credit | Other | Money in. It is often a transfer or a refund, so it is not counted as income. |

Income and investment also have a "Not sure" sub-category, for when a person knows only the type.

### Until matching splits them

The bank shows some amounts as one row. These hold the row until matching replaces it with its parts:

| Type | Category | Sub-category |
|---|---|---|
| Income | Salary | Net pay, to be split |
| Investment and redemption | Funds | To be matched |
| Loan repayment | Loan | Instalment, to be split |

Tax and other deductions come only from the salary slip. Their categories are added with that step.

### Cash

`cash_transactions` is one list of all cash, and the view `v_cash` shows the **cash in hand** after each row.

| Kind | Effect | Added by |
|---|---|---|
| Counted | The start | A person, once |
| Withdrawal | More cash | The ledger, from the bank row |
| Deposit | Less cash | The ledger, from the bank row |
| Spent | Less cash | A person |
| Received | More cash | A person |

- **A withdrawal is not an expense.** The expense is what the cash bought. Counting both would double it.
- Cash that is spent or received also enters `transactions`, where it gets a category like any other row.
  Withdrawals and deposits are there already, as bank rows.
- **A person cannot type a withdrawal or a deposit.** The database refuses it, because the bank row would add
  it again.
- An alert can add a withdrawal before its statement arrives. The statement then completes the same row.
- Withdrawals appear only when the ledger runs, so the cash in hand can look too low until then.
- When a new count is lower than the cash in hand, type the difference as "Cash not recorded".

### Transfers, cash and refunds

| Type | Category | Recognised by |
|---|---|---|
| **Self transfer** | Own account | Both sides match, or the holder's own name |
| | Card payment | The card shows the same payment |
| **Withdrawal** | ATM, cheque or branch | `ATM`, `CASH WITHDRAWAL` |
| **Deposit** | Machine or branch | `CASH DEP` |
| **Transfer** | Money lent, money borrowed | You choose |
| **Other** | Reversed payment | The same amount returned by the same payee |
| | Not classified: money in, money out | You choose |
| **Refund** | Purchase refund | The shop's name on a card credit |
| | Cashback, reward | `CASHBACK`, `REWARD` |
| | Fuel surcharge returned | `FUEL TRXN` |

## Rules

### Evidence

1. **Never change a source row.** The ledger points to it by `source_record_id`, not by
   `transaction_hash`, which can repeat. A row without that ID, such as a salary slip or a fund
   order, is identified by its statement and `source_row_locator`.
2. **Use only `COMPLETED` statements for final totals.** Alerts stay provisional. They never enter a
   final total, and Scapia is reported apart until it has another source.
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
| **Broker funding** | An investment, held as broker cash. Buying shares only turns that cash into shares. |
| **Share and fund orders** | Take the units from one source for each asset, and use CDSL only as a check. Charges get their own line. |
| **Dividends and interest** | Income before tax. Tax deducted is a separate line, and the bank credit is what is left. |
| **NPS, EPF and PPF** | A deposit is an investment. Interest or growth inside the account has no bank row. |
| **Fixed deposit** | Opening it is an investment. At maturity, the principal returns to the bank and only the interest is income. |
| **Loan** | The instalment is an outgo. Its interest is an expense and its principal is a repayment, which is not spending. A fixed amount that the bank takes on top of the schedule is a fee until it is explained. |
| **Money lent** | A transfer to that person. A repayment lowers what they owe. It is spending only when written off. |
| **Cash** | A withdrawal moves money to `cash_transactions`. Cash spending is typed by hand, and the rest stays as cash in hand. |
| **Foreign currency** | Keep the original amount, the currency and the rate. Never add up amounts in different currencies. |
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
| Parts | The parts of a split add up to the source amount |
| Links | The payments linked to a card bill or an asset add up to it, or the difference has a reason |
| Cash | The cash in hand agrees with a count, and is never below zero after all withdrawals are in |
| Rows | Posted, overlapping and "not sure" rows equal the source rows |
| Card payments | Every card payment has a bank row, or is listed with the reason |
| Bank | The ledger balance equals the printed balance on each statement date |
| Card | Purchases, fees, refunds and payments explain the change in what is owed, where the statement prints it |
| Transfers | No confirmed transfer has only one side, apart from accounts without a source |
| Salary | Gross pay less deductions equals net pay and the bank credit |
| Loan | The balance equals `loan_payments` |
| Dues | No pending due is below zero, and a closed one is zero |
| Holdings | Units equal the CDSL, NPS and Vested units on the same date |

## Order of work

Each step needs its own review, a migration, synthetic tests and a check on real rows.

1. **Set up.** Create all the tables: first categories, rules, cash, transactions and decisions, then
   accounts, assets, asset entries, dues and links.
2. **First Lambda,** with its schedule turned off. It adds the statement rows and alerts, joins them, adds
   the cash withdrawals, matches card payments and own transfers, and applies the approved rules.
3. **Assets.** Link funds, PPF, bonds and US deposits first. EPF, NPS, employer shares, metals and broker
   shares follow.
4. **Receivables and liabilities:** money lent and borrowed, deposits and the loan.
5. **Income and what is left:** split the salary, link interest and dividends, then fees and rows that are not
   sure.
6. **Balance check.** Open each account on 1 April 2025. The transactions must explain every printed
   balance.
7. **Schedule,** after two correct months.

Spending can be compared with the spreadsheet after step 2. It is final only after step 6.

### Compared with the spreadsheet

The ledger decides what each transaction means and what it is linked to. The views that look like the sheets
belong to the `analytics` schema and only read. The first ones are written, and the rest follow the ledger.

| Sheet | View | Still needed |
|---|---|---|
| Asset info | `analytics.v_holdings` | The Lambda, the older orders and the opening positions. Prices come later. |
| Investment transactions | `analytics.v_investment_transactions` | The Lambda, and the older orders that only the sheet has |
| Metals and metal items | `source.metal_purchases`, `source.v_metal_items` | Nothing |
| Employer shares | `source.share_plan_transactions` | Nothing |
| Retirement | `source.retirement_transactions` and the NPS views | Nothing |
| Fixed deposits | `ledger.v_fixed_deposits` | The Lambda, the opening amount and the interest |
| Loan | `source.v_loan_payments` | Nothing |
| Receivables and liabilities | `ledger.v_dues`, `ledger.v_due_payments` | The Lambda, and the names |
| Expenses by year and month | `analytics.v_breakdown` | The Lambda and the approved rules |

The dashboard, prices and planned amounts for later months come after the ledger, in the analytics layer.

The ledger is ready when every check passes for the period, and one month agrees with the
maintainer's spreadsheet or each difference is explained.

## Decisions to make

| Question | Suggestion |
|---|---|
| How are matches confirmed? | A review query and a private command, as with bond interest |
| Who approves the first rules? | The maintainer, once, from a list with the matches of each rule |
| Which unknown payments are small? | Below 500 rupees. Larger ones are asked about. |
| Is cashback income? | No. It lowers spending. |
| How are card instalments split? | Check first what the card statement prints |
| How does BookKeeper stay unable to change the ledger? | A separate database role for the ledger |
