# Proposals

What is built, what comes next, and what is only an idea. The [architecture](architecture.md) describes how the built parts
work.

Never add amounts, names, personal goals, account references or holdings here. The examples are made up.

## Contents

1. [At a glance](#1-at-a-glance)
2. [What is live](#2-what-is-live)
   - [2.1 Documents and alerts](#21-documents-and-alerts)
   - [2.2 Salary, pension and assets](#22-salary-pension-and-assets)
   - [2.3 Ledger](#23-ledger)
3. [Investment gains](#3-investment-gains)
4. [Dashboard](#4-dashboard)
   - [4.1 Functional](#41-functional)
   - [4.2 Non-functional](#42-non-functional)
   - [4.3 To be decided](#43-to-be-decided)
5. [Quality report](#5-quality-report)
6. [Taxation](#6-taxation)
7. [Idea: an agent that answers questions](#7-idea-an-agent-that-answers-questions)

## 1. At a glance

```mermaid
flowchart LR
    subgraph live["Live on dev"]
        documents["Documents<br/>and alerts"] --> ledger["Ledger"]
        assets["Salary, pension<br/>and assets"] --> ledger
        ledger --> gains["Investment<br/>gains"]
    end
    subgraph next["Next"]
        dashboard["Dashboard"]
    end
    subgraph planned["Planned"]
        quality["Quality report"]
        tax["Taxation"]
    end
    ledger --> dashboard
    ledger --> quality
    gains --> tax
    quality -.-> dashboard
    dashboard -.-> agent["Idea: agent"]
```

| Proposal | Status | In one line |
|---|---|---|
| **Documents and alerts** | Live on `dev` | Collects statements, investment documents and email alerts, and saves their rows |
| **Salary, pension and assets** | Live on `dev` | Keeps payslips, NPS, PPF, EPF and everything that is owned |
| **Ledger** | Live on `dev` | Says what each payment means, and joins alerts to their statements |
| **[Investment gains](#3-investment-gains)** | Built | Calculates the cost and gain of each sale |
| **[Dashboard](#4-dashboard)** | **Next. Its design is pending.** | The one place to review, correct and plan |
| **[Quality report](#5-quality-report)** | Planned | Shows each month what is missing or does not agree |
| **[Taxation](#6-taxation)** | Planned | Compares the yearly figures with the official documents |
| **Agent** | Idea | Answers questions about the data |

## 2. What is live

### 2.1 Documents and alerts

Investments, email notifications and their ingestion are **one path**: an email arrives, and its rows end up in the database.

| Input | Becomes |
|---|---|
| Bank, card and broker statements, contract notes and CDSL statements | Checked rows of the document |
| Emails of fund orders and of the US account | Checked rows of the email |
| Transaction alerts | A provisional payment, until its statement arrives |

See [from an email to the database](architecture.md#71-from-an-email-to-the-database).

### 2.2 Salary, pension and assets

These are **one group**, because each record says what is earned, saved or owned.

| Record | Comes from |
|---|---|
| Salary | Payslips, which a person uploads |
| NPS, PPF and EPF | Their statements and passbooks |
| Gold, silver, bonds, employer shares and loans | Typed by a person, and compared with a bank row or a slip where one exists |

See the [tables](data-model.md#22-investments-pension-and-salary).

### 2.3 Ledger

The ledger works through ten stages. **Joining alerts to statements is one step of the first stage**, and not a job of its own.

| It decides | Example |
|---|---|
| What a payment means | A card bill is not spending, because the purchases were counted already |
| What it belongs to | A transfer, a loan, a refund or an asset |
| Who decided it | A person, a match or a rule. A person always wins. |

See [how the ledger works](lld/ledger.md).

## 3. Investment gains

**Built.** A command calculates the cost and gain of each sale. See [how it works](lld/investment-gains.md). What follows:

| Next part | What it gives |
|---|---|
| **Evidence** | Each sale says `proven`, `partly proven` or `not known` |
| **Comparison** | Our gains next to the reports of brokers and registrars. They are compared, and never copied. |
| **Yearly close** | A person approves a year when every sale is proven and every check passes. Later changes are shown, and do not alter it. |
| **Gains in the summaries** | A sale is split into its cost, which comes back, and its gain |

## 4. Dashboard

**The next important phase. Its architecture is not designed yet, and this section is updated when it is decided.**

Today a person corrects and types data with SQL. The dashboard replaces that, and it also shows what the data means.

```mermaid
flowchart LR
    person["Person"] <--> dashboard["Dashboard"]
    dashboard -->|"corrects and adds"| data[("source and ledger")]
    data -->|"checks and summaries"| dashboard
```

### 4.1 Functional

| ID | The dashboard must | Area |
|---|---|---|
| D1 | Show the checks that need attention, and let a person explain or close them | Manage |
| D2 | Change the category of a transaction | Manage |
| D3 | Add and correct cash transactions | Manage |
| D4 | Add gold and silver | Manage |
| D5 | Add and correct every other typed record, such as bonds, employer shares, loans and dues | Manage |
| D6 | Show income, spending, investments and holdings, where each total opens to its payments | See |
| D7 | Compare a month with earlier months, and show what is unusual or repeats | See |
| D8 | Plan with goals, budgets and the months that savings would last | Plan |
| D9 | Show the value of what is owned, from prices with a date and a source | Plan |

### 4.2 Non-functional

| ID | Quality | Meaning |
|---|---|---|
| DN1 | **Control** | Each change stores who made it, when, and the old value |
| DN2 | **Evidence** | A document's own rows are never changed. A correction is saved next to them. |
| DN3 | **One truth** | Views calculate and pages only show, so two places never disagree |
| DN4 | **Honesty** | A missing figure is shown as missing, and never as zero. An unfinished month is marked. |
| DN5 | **Privacy** | It needs a sign-in. Amounts are hidden at first, and a category can be marked as private. |
| DN6 | **Cost** | Almost nothing while nobody uses it |

### 4.3 To be decided

| Question | Options to compare |
|---|---|
| Where does it run? | A small private web page, or a ready-made tool |
| How does a person sign in? | Depends on the first answer |
| How are changes saved? | Through an API with fixed actions, and never with free SQL |
| Where do prices come from? | One official source for each kind of asset |

## 5. Quality report

**Planned.** The monthly report and the checks after ingestion are one job. It reads the checks that exist and never repairs
anything.

| It shows | So that |
|---|---|
| New, open and solved findings | A problem is seen in the month in which it appears |
| The statements that arrived, and those that did not | A missing document is not mistaken for no spending |
| Checks that could not run | A report is never clean by accident |

- It runs each month after the ledger, and saves the report in S3. Later, the dashboard shows the same findings.
- It holds dates, reasons and counts. Amounts, names and account numbers stay in the database.

## 6. Taxation

**Planned,** as a module and a schema of its own, next to `ledger` and `analytics`. It only reads the other schemas.

It puts three sources next to each other and corrects none of them to fit another one:

| Made-up example | Ours | Broker reports | AIS | Result |
|---|---|---|---|---|
| Fund, 120 units sold | 1,560 | 1,560 | 1,560 | Agrees |
| Share, 10 units sold | 500 | 500 | missing | Open: a person looks |

| It must | |
|---|---|
| Collect the yearly figures | Gains, salary, other income, deductions and tax that was already paid |
| Link a proof to each figure | Or say that the proof is missing |
| Split gains into short and long term | With the rules of that year, which the tax adviser confirms |
| Give the adviser one file for the year | With every open point in it |
| Calculate the tax | As the last step, after the figures were compared |

It does not file a return, and a person starts it. Documents arrive only a few times a year.

## 7. Idea: an agent that answers questions

**Only an idea.** A person asks in plain words, such as "When did I last buy this fund?", and an agent answers from the data.

If it is ever built, it only reads, shows the proof of each answer, and says "I do not know" when data is missing. Which AI
provider may see private data must be decided first.
