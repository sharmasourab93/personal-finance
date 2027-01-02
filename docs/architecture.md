# Architecture

This is the **high-level design**: what the system does, its modules, how data moves through them, and why. Tables and
columns are in the [data model](data-model.md). The [ledger](lld/ledger.md) and the
[gains](lld/investment-gains.md) have low-level designs, and the [proposals](proposals.md) say what comes next.

The system collects bank, card and investment documents from Gmail, checks them, stores each one once in PostgreSQL, and
then works out what every payment means. It is built for one user, light use and low running cost.

## Contents

1. [The system in one picture](#1-the-system-in-one-picture)
2. [Requirements](#2-requirements)
   - [2.1 Functional](#21-functional)
   - [2.2 Non-functional](#22-non-functional)
   - [2.3 Out of scope](#23-out-of-scope)
3. [Core entities](#3-core-entities)
4. [Modules](#4-modules)
5. [Data](#5-data)
6. [Technologies](#6-technologies)
7. [Flows](#7-flows)
   - [7.1 From an email to the database](#71-from-an-email-to-the-database)
   - [7.2 Saving a document once](#72-saving-a-document-once)
   - [7.3 From evidence to the ledger](#73-from-evidence-to-the-ledger)
   - [7.4 From the ledger to gains](#74-from-the-ledger-to-gains)
8. [Where it runs](#8-where-it-runs)
9. [Events and schedules](#9-events-and-schedules)
   - [9.1 Schedules](#91-schedules)
10. [Failure and recovery](#10-failure-and-recovery)
11. [Monitoring and observability](#11-monitoring-and-observability)
   - [11.1 Messages through SNS](#111-messages-through-sns)
12. [Deployment](#12-deployment)
13. [Trade-offs](#13-trade-offs)
14. [Known limitations](#14-known-limitations)

## 1. The system in one picture

```mermaid
flowchart TD
    gmail["Gmail"] --> reader
    subgraph collect["1. Collect"]
        reader["Email Reader"] --> bucket[("S3: documents")]
    end
    subgraph save["2. Save the evidence"]
        keeper["BookKeeper"] --> source[("source: what documents say")]
    end
    subgraph explain["3. Explain it"]
        job["Ledger job"] --> ledger[("ledger: what it means")]
        ledger <--> gains["Gains command"]
    end
    subgraph show["4. Show it"]
        quality["quality: checks"]
        analytics["analytics: summaries"]
    end
    person["Person"]
    bucket --> keeper
    source --> job
    source --> quality
    ledger --> analytics
    person -.->|"salary slips"| bucket
    person -.->|"typed records"| source
    person -.->|"rules and decisions"| ledger
```

The gains command and the summaries also read `source`, which the picture leaves out.

| Step | Question it answers | Runs |
|---|---|---|
| **1. Collect** | Which documents arrived? | On the 25th of each month, or when a person starts it |
| **2. Save the evidence** | What does each document say? | When a file arrives in S3 |
| **3. Explain it** | What was each payment for, and what is owned? | The ledger on the 25th of each month, [after the scans](#91-schedules). The gains when a person starts the command. |
| **4. Show it** | Does everything agree, and where did the money go? | When a person reads a view |

**One rule shapes the whole design:** the evidence is never changed. A wrong category or match is corrected in `ledger`,
and what the document said stays in `source`. See [decision 0007](adr/0007-evidence-and-meaning-apart.md).

## 2. Requirements

### 2.1 Functional

| ID | The system must | Status |
|---|---|---|
| F1 | Find new messages in selected Gmail labels, on a schedule or on request | Live |
| F2 | Collect the documents of each message. A person can also upload one by hand. | Live |
| F3 | Read bank account and credit card statements of popular Indian banks | Live |
| F4 | Read investment, pension and salary documents | Live |
| F5 | Read transaction alerts, and join each one to its statement row when the statement arrives | Live |
| F6 | Check what was read against the figures printed on the document | Live |
| F7 | Save each document and its rows once. Detect copies, and hold conflicting versions for review. | Live |
| F8 | Build a ledger that says what each payment means, and counts nothing twice | Live, on a monthly schedule |
| F9 | Calculate the cost and gain of each sale | Live, as a command that a person starts |
| F10 | Report income, spending and investments | SQL views. The [dashboard](proposals.md#4-dashboard) is next. |
| F11 | Apply database changes in order and only once | Live |

**Live** means that it is in use on `dev`, the only environment, and has automated tests with made-up data.

**Banks and providers are not part of the design.** Each document layout has its own
[reader](../personal_finance/book_keeper/statement_readers/readers), so a new bank needs a reader and its Gmail label, and
the flow stays the same. A layout without a reader is rejected, never guessed.

### 2.2 Non-functional

| ID | Quality | How the design meets it |
|---|---|---|
| N1 | **Correctness:** reject data that looks wrong | Exactly one reader must match. One unclear row refuses the whole document, so nothing is saved in part and no row is skipped silently. Totals are compared where the reader supports it. Amounts are exact decimals. |
| N2 | **Idempotency:** repeated work changes nothing | Conditional writes in DynamoDB, claims and unique indexes in Aurora, and ledger stages that skip what exists |
| N3 | **Reliability:** a failure does not lose work | Queues, three attempts and dead-letter queues. The next start of the ledger continues an unfinished run. |
| N4 | **Isolation:** one bad document does not block others | One task or message per invocation, and one database transaction per document |
| N5 | **Security:** protect documents and data | A private network, encrypted storage and read-only access to Gmail |
| N6 | **Privacy:** keep financial data out of logs | Fixed reason codes and counts instead of content |
| N7 | **Traceability:** link every result to its evidence | A ledger row points to its source row, and a source row to its statement, page and S3 file version |
| N8 | **Explainability:** show who decided what | Each category stores who chose it and why, and every change is kept |
| N9 | **Observability:** show what failed, where and why | Structured logs, metrics, alarms and a dashboard. See [monitoring](#11-monitoring-and-observability). |
| N10 | **Cost:** stay low when idle | Lambda, and a database that pauses |

### 2.3 Out of scope

Real-time processing, moving money and high availability.

## 3. Core entities

An entity is a thing that the system keeps track of.

| Entity | What it is | Identified by |
|---|---|---|
| **Label** | A Gmail label to scan, with its checkpoint and the folder of its files | Connection and label ID |
| **Email** | A message that was found, and how far its extraction is | Connection and message ID |
| **Document** | A stored PDF, or the JSON of one alert or investment email | S3 bucket, key and version |
| **Document record** | The processing of one document: its claim, its result and its original when it is a copy | Statement ID. Copies are found by file name or document key, content and PDF hash. |
| **Source row** | One line that a document prints, such as a payment, a trade or a holding | Document record and position |
| **Alert** | One payment that an email announced, before its statement arrives | Connection and message ID |
| **Ledger transaction** | One payment with its meaning. It joins a source row and its alert. | Transaction ID, and the rows it points to |
| **Category and rule** | The name for a kind of payment, and the text that leads to it | Category ID, rule ID |
| **Link** | What a payment belongs to: a card bill, an own transfer, an asset or a due | The payment and its other side |
| **Account** | An own bank account or card, with its opening balance | Account ID |
| **Asset and entry** | Something that is owned, and each time it goes up or down | Asset ID. An entry also has the key of its source row. |
| **Due** | Money that a person or a loan owes, or is owed | Due ID |
| **Gain calculation** | One complete result: which purchase each sale used, its cost and its gain | Calculation ID |

```mermaid
flowchart LR
    label["Label"] --> email["Email"] --> document["Document"] --> record["Document record"]
    record --> row["Source row"] --> transaction["Ledger transaction"]
    record --> alert["Alert"] --> transaction
    transaction --> category["Category"]
    transaction --> link["Link"]
    link --> account["Account"]
    link --> due["Due"]
    link --> asset["Asset entry"] --> gain["Gain calculation"]
```

Labels and emails are in DynamoDB, documents are in S3, and everything else is in Aurora. The [data model](data-model.md) has
the tables.

## 4. Modules

Each module is one folder under [personal_finance](../personal_finance), and is deployed on its own. Its README
introduces it.

| Module | Its one job | Runs as |
|---|---|---|
| [`email_reader`](../personal_finance/email_reader) | Finds emails, stores their PDFs and turns alert emails into JSON. The only module that reads Gmail. | Lambda |
| [`book_keeper`](../personal_finance/book_keeper) | Turns a stored document into checked rows, and saves them once | Lambda |
| [`ledger`](../personal_finance/ledger) | Decides what each row means: matches transfers, income, loans, assets and refunds, then applies rules. It also calculates the gains. | Lambda, and a command for the gains |
| [`nat_switch`](../personal_finance/nat_switch) | Creates the NAT instance before the monthly work, and deletes it after | Lambda |
| [`data-auto-deploy`](../personal_finance/data-auto-deploy) | Applies numbered SQL files to the database, in order | GitHub Actions |

**No module calls another one.** They meet only through files, queues and the database, so each can fail and change on its own.

## 5. Data

The database has four schemas, and each has one purpose:

| Schema | Holds | Written by |
|---|---|---|
| `source` | What documents and typed records say | BookKeeper, or a person |
| `ledger` | What it means, what is owned, and the gains | The ledger job, the gains command, or a person |
| `quality` | Checks of `source` | A person, for accepted findings and card limits |
| `analytics` | Views for reading | Nothing. They are only views. |

The [data model](data-model.md) describes the tables of each schema, and how they prevent duplicates.

## 6. Technologies

| Area | Technology | Used for |
|---|---|---|
| **Language** | Python 3.14 | All modules |
| **Compute** | AWS Lambda | The four modules that run in AWS |
| **Database** | Aurora PostgreSQL 17, Serverless v2 | Documents, the ledger and the gains. Transactions, constraints and locks prevent duplicates. |
| | RDS Data API | Sends SQL without a direct connection |
| | DynamoDB and its Streams | Which emails were seen and how far each label was scanned. A new email starts its extraction. |
| **Files** | S3, with versions | Keeps the documents, so that one can be read again without Gmail |
| **Messages** | SQS | Retries one email or document at a time, and keeps what failed |
| | SNS | Passes new files from S3 to the queue of BookKeeper. **Planned:** a second topic that emails when an alarm turns red. |
| | EventBridge | The schedules, and events that a person sends |
| **Email** | Gmail API | Reads messages |
| **PDFs** | pypdf, pdfplumber | Open a file, and read its text and tables |
| **Settings** | SSM Parameter Store, Secrets Manager | Keep settings out of the code |
| **Network** | VPC, one NAT instance during the monthly work, gateway endpoints | Keeps the Lambdas and the database private |
| **Monitoring** | CloudWatch | Logs, metrics, alarms and the dashboard |
| **Deployment** | CloudFormation, GitHub Actions | Defines the infrastructure, tests each change and deploys it |
| **Quality** | pytest, PostgreSQL 16, pglast, Black, isort | Tests, checks of migrations, and formatting |

## 7. Flows

### 7.1 From an email to the database

```mermaid
flowchart TD
    start["Schedule or person"] --> discover

    subgraph reader["Email Reader Lambda"]
        discover["Find new messages"]
        dispatch["Queue each message"]
        extract["Store the PDF, or read the alert"]
    end

    discover --> emails[("DynamoDB: emails")]
    emails -->|"stream"| dispatch --> work["SQS: extraction queue"] --> extract
    extract --> bucket[("S3")]
    upload["Person uploads a salary slip"] --> bucket
    bucket --> topic["SNS"] --> intake["SQS: ingestion queue"] --> keeper["BookKeeper Lambda"]
    keeper -->|"RDS Data API"| aurora[("Aurora: source")]
```

The path of the file decides what BookKeeper does with it: a statement, a salary slip, an investment email or an alert.
Some records have no document that can be read, such as gold, bonds and provident funds. A person types them once.

### 7.2 Saving a document once

SQS can deliver a message more than once, and the same statement can arrive in several emails. BookKeeper claims a document
before reading it, then checks its identity in the same transaction that saves the rows.

```mermaid
sequenceDiagram
    participant Q as Ingestion queue
    participant B as BookKeeper
    participant S as S3
    participant D as Aurora

    Q->>B: File notification
    B->>D: Record message and claim document
    alt Already completed
        D-->>B: Nothing to do
        B-->>Q: Acknowledge
    else Claimed by another worker
        D-->>B: Busy
        B-->>Q: Fail, retry later
    else Claim granted for 125 seconds
        B->>S: Read the exact file version
        B->>B: Select reader and check totals
        B->>D: Begin transaction and compare identity
        alt New document
            B->>D: Save rows, complete claim, commit
            B-->>Q: Acknowledge
        else Exact copy
            B->>D: Link to original, commit
            B-->>Q: Acknowledge
        else Conflicting version
            B->>D: Roll back, mark as failed
            B-->>Q: Fail, needs review
        end
    end
```

If a worker crashes, its claim expires and the next delivery can take over. If a slow worker loses its claim, its
transaction rolls back. [Decision 0005](adr/0005-statement-identity.md) explains how copies and conflicts are found.

### 7.3 From evidence to the ledger

One run has ten stages in a fixed order. **Matching comes before rules, because the text of a payment can mislead.**

```mermaid
flowchart TD
    begin["Start, or continue the run that did not finish"] --> rows
    rows["1. Add new rows. An alert and its statement row become one."] --> facts
    facts["2 to 6. Match with other records:<br/>people who owe, transfers, salary and loan, assets, refunds"] --> rules
    rules["7 to 9. Sort the rest:<br/>approved rules, cash and deposits, a likely type"] --> check
    check["10. Check, and count what a person must decide"] --> done["Completed"]
    person["A person's decision"] -.->|"always wins"| facts
    person -.-> rules
```

- **Each stage saves its rows and its `done` mark together.** After a crash, the run continues at the first stage that is
  not done.
- **Only one run works at a time.** The table `ledger.runs` is the lock.
- **Nothing is guessed silently.** An unknown payment says `not_sure`, and a record that waits for its other half is listed
  in `ledger.open_records`.
- A **check** run does everything and saves nothing.

The [low-level design](lld/ledger.md) describes each stage, match and check.

### 7.4 From the ledger to gains

```mermaid
flowchart LR
    ledger[("ledger: purchases and sales")] --> facts
    source[("source: orders, contract notes,<br/>CDSL, typed trades")] --> facts
    facts["Collect the date, price, money<br/>and fees of each trade, with its proof"] --> lots
    lots["First bought, first sold,<br/>for each account"] --> compare
    compare["Compare units and cost with CDSL"] --> save["Save a new calculation,<br/>only when the result changed"]
```

An old calculation is never changed. A sale without a known cost gets a reason instead of a gain. The
[low-level design](lld/investment-gains.md) has the rules and the reasons.

## 8. Where it runs

```mermaid
flowchart LR
    triggers["Starts them:<br/>EventBridge, SQS,<br/>DynamoDB Streams"] --> lambdas
    subgraph private["VPC, private subnets"]
        lambdas["Email Reader,<br/>BookKeeper and<br/>ledger Lambdas"]
    end
    subgraph public["VPC, public subnet"]
        nat["NAT instance"]
    end
    subgraph database["VPC, private subnets"]
        aurora[("Aurora<br/>PostgreSQL")]
    end
    lambdas -->|"gateway endpoint"| stores[("S3 and<br/>DynamoDB")]
    lambdas --> nat
    nat --> gmail["Gmail, SQS<br/>and SSM"]
    nat --> dataapi["RDS Data API"]
    laptop["Person's computer:<br/>gains command"] --> dataapi
    dataapi --> aurora
    switch["NAT switch<br/>Lambda"] -.->|"creates and deletes"| nat
```

The three boxes are parts of one VPC. Everything outside them is managed by AWS, apart from
Gmail and the person's computer. All Lambdas write their logs to CloudWatch, which holds the alarms and the dashboard.

- **No Lambda connects to Aurora directly.** They send SQL to the RDS Data API, which runs it on the database. See
  [decision 0003](adr/0003-aurora-serverless.md).
- **S3 and DynamoDB use gateway endpoints.** Everything else leaves through one NAT instance. Without it, the Lambdas
  lose Gmail and the database.
- **The NAT instance exists only during the monthly work.** The [NAT switch](../personal_finance/nat_switch) creates it at
  01:30 on the 25th, and deletes it from 04:00, once no work is running. It runs outside the VPC, so it also works without a
  NAT.
- **On another day, turn it on first.** An upload, a scan or a ledger run fails without it. Send `NAT_ON` before and `NAT_OFF`
  after, as in [section 9.1](#91-schedules).

## 9. Events and schedules

There is no public API. The modules communicate through events, which carry references and never the content of a statement.

| Event | From and to | Contains |
|---|---|---|
| `EMAIL_DISCOVERY` | EventBridge or a person, to the Email Reader | Required `has_attachment` (`true` for PDFs, `false` for alerts), and an optional label name |
| New email record | DynamoDB Streams to the Email Reader | The new DynamoDB record |
| Extraction task | Email Reader to itself, through SQS | `EMAIL_EXTRACTION` marker, connection and message ID only |
| File created | S3 to BookKeeper, through SNS and SQS | S3 bucket, key and version |
| `LEDGER_JOB` | EventBridge or a person, to the ledger job | `action` and `started_by` |
| `NAT_SWITCH` | EventBridge or a person, to the NAT switch | `action` and `started_by` |

### 9.1 Schedules

All schedules are in [one file](../infra/params/email-discovery-schedules.json), with their times in India time. A
person can also start any of them, on or off, with the [Invoke Scheduled Event](../.github/workflows/invoke-email-discovery.yml) pipeline.

| Event | When | State |
|---|---|---|
| `ALL_STATEMENTS`, `ALL_ALERTS` | The 25th of each month at 02:00 | On |
| One event for each label | Only through the pipeline | Off |
| `LEDGER_RUN` | The 25th of each month at 02:45 | On |
| `LEDGER_CHECK`, `LEDGER_OPEN_RECORDS`, `LEDGER_ABANDON` | Only through the pipeline | Off |
| `NAT_ON` | The 25th of each month at 01:30 and 01:45 | On |
| `NAT_OFF` | The 25th of each month at 04:00, 05:00 and 06:00 | On |
| `NAT_CONFIRM_OFF` | The 25th of each month at 06:30 | On |

- **Why the 25th:** the slowest bank statements of the month before have normally arrived, and so have the card bills that
  hold the end of that month. A later statement is collected in the next month.
- **Why 02:45:** the scans and BookKeeper need about 10 minutes. The ledger does not check that they have finished.
- **Change a schedule:** edit the file and run **Deploy Personal Finance EventBridge** with the preview option off.
- **Run an event now:** run the **Invoke Scheduled Event** pipeline and choose its name. A successful run means that the event
  was sent, so check the logs for the result.
- **Add an event:** add it to the file and to the list in the invoke workflow. A test checks that they match.

## 10. Failure and recovery

| Failure | What happens | Where it ends up |
|---|---|---|
| Discovery fails partway | The checkpoint does not move, so the next run repeats the scan. Messages already recorded are skipped. | Retried by AWS, then the Email Reader dead-letter queue |
| A new record cannot be queued | The stream batch is retried three times. | Email Reader dead-letter queue |
| An email cannot be extracted | The task has three attempts, about two minutes apart. | Extraction dead-letter queue |
| The database is paused | BookKeeper waits up to one minute, then fails the message for retry. The ledger waits up to five. | Ingestion queue, or a failed start |
| A document cannot be read or saved | The message has three attempts, about two and a half minutes apart, even if the cause is permanent. | Ingestion dead-letter queue |
| A ledger stage fails | It is tried up to three times if the cause can go away by itself. Then the run stops, and the next start continues it. | `ledger.runs`, with a reason |
| The NAT instance cannot be created | The second start, 15 minutes later, tries again. Without a NAT, the scans and the ledger fail too. Start them by hand after `NAT_ON` works. | A reason in the logs, and an alarm |
| Work still runs when the NAT should go | The NAT stays, and the next start an hour later tries again. | An alarm at 06:30 if it is still there |
| The ledger job crashes or times out | The stage that was running leaves nothing behind, and earlier stages stay saved. The job does not restart by itself. The next start, at least 20 minutes after that stage began, continues the run. | `ledger.runs` |
| One ledger record cannot be used | The others continue. Each run tries it again. | `ledger.open_records` |

Dead-letter queues keep messages for 14 days, and a person returns them to the queue after the cause is fixed. Every final
failure also turns an [alarm](#11-monitoring-and-observability) red.

**Timeouts depend on each other.** A claim must outlast its worker, and a message must stay hidden for longer than one
attempt can take.

| | Lambda timeout | Claim or lock | Queue visibility timeout |
|---|---|---|---|
| Email Reader | 15 minutes | None | 16 minutes, or two minutes after a reported failure |
| BookKeeper | 2 minutes: one for Aurora and one for the document | 125 seconds | 2.5 minutes |
| Ledger job | 15 minutes | 20 minutes | No queue |

**Why the Email Reader has such a long limit:** one Lambda both scans Gmail and extracts emails. A scan pauses about 1.6
seconds for each new message to respect the limits of Gmail, so a large one takes minutes. Lambda does not accept a queue whose
visibility timeout is shorter than its own timeout. The 16 minutes only matter after a crash, because a reported failure is
tried again after two.

## 11. Monitoring and observability

Most work runs without anyone watching, and some of it only once a month. So the system must show by itself what failed, where
and why.

```mermaid
flowchart LR
    lambdas["Email Reader, BookKeeper,<br/>ledger and NAT switch"] -->|"one line for each failure,<br/>with its reason"| logs["CloudWatch<br/>logs"]
    services["Lambda, SQS<br/>and schedules"] -->|"errors, waiting work,<br/>lost starts"| metrics["CloudWatch<br/>metrics"]
    logs --> alarms["Twelve alarms"]
    metrics --> alarms
    logs --> dashboard["Dashboard"]
    metrics --> dashboard
    alarms --> dashboard
    alarms -.->|"planned"| topic["SNS:<br/>alarm topic"] -.-> mail["Email to the<br/>maintainer"]
```

| Question | Where the answer is |
|---|---|
| **Did a module fail?** | One failure alarm for each of the four Lambdas. Two more show that a ledger run or the NAT switch stopped. |
| **What failed, and why?** | The dashboard lists each item with a fixed reason and its attempt. |
| **Is work stuck or given up?** | Alarms on the age of waiting messages, and on the three dead-letter queues |
| **Did a schedule not start?** | An alarm for a start that AWS gave up on. The dashboard also shows the last finished work of each module. |
| **How long do runs take?** | Metrics of each Lambda. The ledger also sends the time and the counts of each stage. |
| **Is the data itself right?** | Not in CloudWatch. The checks are views in the database: the `quality` schema and `ledger.v_checks`. |

- **An alarm means that retries are over.** An email or a document turns it red at the third attempt, so a problem that fixes
  itself stays quiet.
- **The code knows nothing about alarms.** It only writes log lines and metrics. The alarms are in
  [monitoring.yml](../infra/cfn/monitoring.yml), and tests check that their names match the code.

### 11.1 Messages through SNS

**Planned, not built.** Today an alarm only changes colour, so a person must open the dashboard.

SNS then gets a second role. A new topic receives the alarms and sends an email to the maintainer. It is separate from the topic
that carries new files, so that an alarm never reaches BookKeeper. The email names the alarm, and so the module that failed. The
item and its reason are on the dashboard.

The [monitoring guide](monitoring.md) explains each alarm, each reason and what to do.

## 12. Deployment

Everything is defined in [CloudFormation](../infra/cfn) and deployed by [GitHub Actions](../.github/workflows), in this order:

1. Network, then storage, messaging and the database
2. Email Reader and BookKeeper
3. Ledger and NAT switch
4. EventBridge, which needs the Email Reader, the ledger and the NAT switch
5. Monitoring

[One workflow](../.github/workflows/deploy-lambda.yml) deploys the Lambdas: one of them, or all.
[Another](../.github/workflows/delete-cloudformation-stack.yml) deletes a stack, but never one that holds data.

A person starts each of these workflows. **Only SQL deploys by itself:** merging a changed migration into `dev` applies it. The
[migration runner](../personal_finance/data-auto-deploy/deploy.py) records checksums, takes a lock, stops at the first
failure, and rejects statements that would delete stored data.

The [test workflow](../.github/workflows/personal-finance-unittests.yml) deploys nothing. It runs the affected tests on each
pull request, and all of them after a merge to `dev`.

## 13. Trade-offs

The reasoning is in the [decision records](adr/README.md).

| Decision | Benefit | Cost |
|---|---|---|
| [Separate Lambdas](adr/0001-separate-lambdas.md) | Each can fail and change on its own | More infrastructure to follow |
| [Extraction through DynamoDB Streams and SQS](adr/0002-queued-extraction.md) | One failed email is retried on its own | More components, and every step must tolerate repeats |
| [Aurora Serverless v2 that pauses when idle](adr/0003-aurora-serverless.md) | Low cost for light use | The first request after a pause waits |
| [A small custom migration runner](adr/0004-custom-migration-runner.md) | Checks that are specific to this project | Must be maintained here, and does less than Alembic or Flyway |
| [Several ways to identify a statement](adr/0005-statement-identity.md) | A repeated file does not change totals | Conflicts need a person |
| [The ledger as a job with stages](adr/0006-ledger-job.md) | It sees all records at once, and can continue after a crash | The ledger is only as fresh as its last run |
| [Evidence and meaning apart](adr/0007-evidence-and-meaning-apart.md) | A wrong category never damages a record | Two places to look, and one more step |
| [Gains started by a person](adr/0008-gains-by-hand.md) | Simple, and a person sees the result before it is saved | Gains are not up to date by themselves |
| One NAT instance, only during the monthly work | Cheaper than a managed NAT gateway, and no cost in between | A single point of failure, and work on another day needs it turned on first |

## 14. Known limitations

- **Built for one user and one mailbox.** The system connects to a single Gmail account through the Gmail API. Its storage
  paths and tables do not separate users, and some workflows support only `dev`. Growing to many users would be a challenge: each
  needs an own sign-in and separate data, and the limits of Gmail slow down large scans.
- **A new document layout needs a code change.** When a bank changes the format of its PDF, the reader no longer recognises it.
  The document is refused and nothing of it is saved. Each layout has its own reader, so only that reader is adapted, or
  [a new one is added](../CONTRIBUTING.md#add-a-statement-reader), and the rest stays the same. The stored document is then
  processed again.
- **Alarms send no messages yet.** A person must open the [dashboard](monitoring.md), until the
  [alarm topic](#111-messages-through-sns) is built.
- **The NAT instance is a single point of failure.**
- **Typed records depend on the person who types them.**

[architecture.drawio](assets/architecture.drawio) holds older sketches, and the maintainer updates it by hand. Where the two
differ, this page is right.
