# Architecture

The system reads bank and card statements from Gmail, checks them and stores
each statement once in PostgreSQL. It is built for one user, light use and low
running cost.

## 1. Requirements

### Functional

| ID | The system must | Status |
|---|---|---|
| F1 | Find new messages in selected Gmail labels | Deployed, Tested |
| F2 | Unlock password-protected PDFs and store them | Deployed, Tested |
| F3 | Read statements from HDFC, ICICI, SBI and Bank of Baroda accounts, and HDFC, ICICI, SBI and Federal (Scapia) credit cards | Deployed, Tested |
| F4 | Check extracted transactions against the figures printed on the statement | Deployed, Tested; [some checks are missing](#known-limitations) |
| F5 | Save each statement and its transactions once | Deployed, Tested |
| F6 | Detect copies, and flag conflicting versions for review | Deployed, Tested |
| F7 | Apply database changes in order and only once | Deployed, Tested |
| F8 | Run discovery on a schedule | Tested, not deployed |
| F9 | Read investment statements and transaction alerts | Alerts and the Zerodha, Coin, CDSL, NPS and Vested readers are deployed and tested. Matching alerts to statements is planned; see the [proposals](proposals/README.md). |
| F10 | Build a ledger that does not count transfers twice, and report on it | Planned |

**Deployed** is confirmed by the maintainer and cannot be verified from this
repository. **Tested** means automated tests pass using fakes and mocks, not
AWS, Gmail or a real PostgreSQL database.

### Non-functional

| ID | Quality | How the design meets it |
|---|---|---|
| N1 | **Correctness:** reject data that looks wrong | Exactly one reader must match, and unclear rows are rejected. Totals or balances are compared where the reader supports it. Amounts are saved as exact decimals. |
| N2 | **Idempotency:** repeated delivery changes nothing | Conditional writes in DynamoDB, and claims and unique indexes in Aurora |
| N3 | **Reliability:** a failure does not lose work | Queues, limited retries and dead-letter queues |
| N4 | **Isolation:** one bad document does not block others | One extraction task or statement message per invocation, and one database transaction per statement |
| N5 | **Security:** protect documents and credentials | Private database, encrypted storage, and only one component that unlocks PDFs |
| N6 | **Privacy:** keep financial data out of logs | Fixed reason codes instead of content |
| N7 | **Traceability:** link every row to its source | Each row records its statement, position and page. Each statement records its S3 file version. |
| N8 | **Cost:** stay low when idle | Lambda, and a database that pauses |

### Out of scope

Multiple users, real-time processing, moving money and high availability.

## 2. Core entities

| Entity | What it is | Identified by |
|---|---|---|
| **Watched label** | A Gmail label to scan, with its checkpoint | Connection and label ID |
| **Email** | A discovered message and its extraction state | Connection and message ID |
| **Document** | A stored PDF, or the JSON for one email alert | S3 bucket, key and version |
| **Delivery** | A queue message received by BookKeeper | SQS message ID |
| **Statement** | One processing record for a document, with its claim and result | Statement ID; copies are found by filename, content and PDF hash |
| **Transaction** | One row in a statement | Statement ID and row position |

Watched labels and emails are in DynamoDB. Deliveries, statements and
transactions are in Aurora.

## 3. Interfaces

There is no public API. Components communicate through events.

| Event | From and to | Contains |
|---|---|---|
| `LEDGER_JOB` | Operator, or EventBridge, to the ledger job | `action` and `started_by` |
| `EMAIL_DISCOVERY` | Operator, or EventBridge, to Email Reader | Required `has_attachment` (`true` for PDFs, `false` for notifications) and an optional label name |
| New email record | DynamoDB Streams to Email Reader | The new DynamoDB record |
| Extraction task | Email Reader to itself, through SQS | `EMAIL_EXTRACTION` marker, connection and message ID only |
| Statement created | S3 to BookKeeper, through SNS and SQS | S3 bucket, key and version |

Events carry references, not statement content.

### Discovery schedules

EventBridge Scheduler sends each event to the event bus. One rule passes the
discovery events to the Email Reader, and another passes the ledger events to
the ledger job. All schedules are in
[one file](../infra/params/email-discovery-schedules.json), with their times and
`ENABLED` or `DISABLED`. Times are in India time.

- **Change a schedule:** edit the file and run **Deploy Personal Finance
  EventBridge** with the preview option off.
- **Run an event now:** run **Invoke Scheduled Event** and choose its name. This
  also works for a disabled schedule. A successful run means the event was sent,
  so check the logs of the Email Reader or the ledger for the result.
- **Add an event:** add it to the file and to the list in the invoke workflow. A
  test checks that they match.

## 4. High-level design

This view shows the components and network. The [README](../README.md#how-it-works-in-brief)
has the step-by-step data flow.

```mermaid
flowchart LR
    gmail["Gmail API"]

    subgraph account["AWS account"]
        subgraph vpc["VPC"]
            subgraph public["Public subnet"]
                nat["NAT instance"]
            end
            subgraph private["Private subnets"]
                reader["Email Reader Lambda"]
                keeper["BookKeeper Lambda"]
                ledger["Ledger Lambda, not deployed yet"]
                aurora[("Aurora PostgreSQL")]
            end
        end

        subgraph regional["Regional services, outside the VPC"]
            dynamo[("DynamoDB")]
            bucket[("S3")]
            topic["SNS topic"]
            intake["SQS: ingestion queue"]
            work["SQS: extraction queue"]
            params["SSM Parameter Store"]
            dataapi["RDS Data API"]
        end
    end

    reader -->|"Gateway endpoint"| dynamo
    reader -->|"Gateway endpoint"| bucket
    keeper -->|"Gateway endpoint"| bucket
    reader --> nat
    keeper --> nat
    ledger --> nat
    nat --> gmail
    nat --> work
    nat --> params
    nat --> dataapi
    dataapi --> aurora
    bucket --> topic
    topic --> intake
```

**What runs in the VPC:** the Lambdas, the NAT instance and Aurora. The other
services are managed by AWS and have no place in a subnet, so the Lambdas reach
them in one of two ways:

| Route | Used for |
|---|---|
| Gateway endpoint | S3 and DynamoDB. This traffic does not use the NAT instance. |
| NAT instance | Gmail, SQS, SSM and the RDS Data API |

Aurora is inside the VPC, but the Lambdas do not connect to it directly. They
send SQL to the RDS Data API, which runs it on the database. See
[decision 0003](adr/0003-aurora-serverless.md).

AWS also delivers queue messages and DynamoDB stream records to the Lambdas. That
traffic is not shown.

| Component | Why it exists |
|---|---|
| **Email Reader** | The only component that reads Gmail or unlocks PDFs, so those credentials stay in one place. |
| **DynamoDB** | Remembers which emails were seen and how far each label was scanned. |
| **Extraction queue** | Retries one email at a time without repeating the scan. |
| **S3** | Keeps the unlocked documents, so a statement can be processed again without Gmail. |
| **SNS and ingestion queue** | Separate the two Lambdas, so BookKeeper can fail or pause without affecting the Email Reader. |
| **BookKeeper** | Turns a PDF into checked transactions and saves them. |
| **Aurora PostgreSQL** | Uses transactions, constraints and locks to prevent duplicates. |

## 5. Key design: saving a statement once

SQS can deliver a message more than once, and the same statement can arrive in
several emails. BookKeeper claims a document before reading it, then checks its
identity in the same transaction that saves the rows.

```mermaid
sequenceDiagram
    participant Q as Ingestion queue
    participant B as BookKeeper
    participant S as S3
    participant D as Aurora

    Q->>B: Statement notification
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
        alt New statement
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

Email alerts follow the same steps, but are saved in
`source.transaction_notifications` and never as statement rows. The file path
decides which reader runs.

If a worker crashes, its lease expires and the next delivery can take over. If a
slow worker loses its claim, its transaction rolls back.

Code: [aurora_writer.py](../personal_finance/book_keeper/database_writer/aurora_writer.py),
[notification_writer.py](../personal_finance/book_keeper/database_writer/notification_writer.py),
[migration 0008](../personal_finance/data-auto-deploy/sql/source/0008_statement_identity_and_message_trace.sql)

## 6. Failure and recovery

| Failure | What happens | Where it ends up |
|---|---|---|
| Discovery fails partway | The checkpoint does not move, so the next run repeats the scan. Messages already recorded are skipped. | Error returned to the caller |
| A new record cannot be queued | The stream batch is retried three times. | Email Reader dead-letter queue |
| An email cannot be extracted | The task has three attempts, about two minutes apart. | Extraction dead-letter queue |
| The database is paused | BookKeeper waits up to one minute, then fails the message for retry. | Ingestion queue |
| A statement cannot be read or saved | The message has three attempts, about two and a half minutes apart, even if the cause is permanent. | Ingestion dead-letter queue |

Dead-letter queues keep messages for 14 days. Someone must notice them and return
them to the queue by hand.

**Timeouts depend on each other.** A claim must outlast its worker, and a message
must stay hidden for longer than one attempt can take.

| | Lambda timeout | Claim lease | Queue visibility timeout |
|---|---|---|---|
| Email Reader | 15 minutes | None | 16 minutes, or two minutes after a reported failure |
| BookKeeper | 2 minutes: one for Aurora and one for the document | 125 seconds | 2.5 minutes |

## 7. Deployment

Everything is defined in [CloudFormation](../infra/cfn) and deployed by
[GitHub Actions](../.github/workflows). The network stack comes first, then
storage, messaging and the database, then the two Lambdas.

- **Outbound traffic** uses a single NAT instance. The
  [network template](../infra/cfn/network.yml) also supports NAT gateways or no
  outbound access.
- **S3 and DynamoDB** use gateway endpoints and do not pass through the NAT
  instance.
- **The ledger job** is a third Lambda, not deployed yet. It runs in the private subnets and reaches the RDS Data
  API through the NAT instance. The [ledger proposal](proposals/ledger.md#15-deploying-and-starting-it) has the steps.
- **The database** is not public. Lambdas use the RDS Data API, and local access
  uses an SSM tunnel that can be stopped when it is not needed.
- **Schema changes** run through a
  [migration runner](../personal_finance/data-auto-deploy/deploy.py) that records
  checksums, takes a lock and rejects statements that would delete stored data.

The [test workflow](../.github/workflows/personal-finance-unittests.yml) is
separate and deploys nothing. It runs the affected tests on each pull request, and
all of them after a merge to `dev`.

Security controls and gaps are in the [security policy](../SECURITY.md).

## 8. Trade-offs

The reasoning is in the [decision records](adr/README.md), which also cover the
[separate Lambdas](adr/0001-separate-lambdas.md) and
[statement identity](adr/0005-statement-identity.md).

| Decision | Benefit | Cost |
|---|---|---|
| [Aurora Serverless v2 that pauses when idle](adr/0003-aurora-serverless.md) | Low cost for light use | The first request after a pause waits, so BookKeeper needs readiness logic |
| [Extraction through DynamoDB Streams and SQS](adr/0002-queued-extraction.md) | One failed email is retried on its own | More components, and every step must tolerate repeats |
| [A small custom migration runner](adr/0004-custom-migration-runner.md) | The simplest option at the time, with checks specific to this project | Must be maintained here, and does less than Alembic or Flyway |
| One NAT instance | Cheaper than a managed NAT gateway | If it stops, the Lambdas lose Gmail and database access |

## Known limitations

- **Alarms send no messages.** Failures show on the [dashboard](monitoring.md) once its stack is deployed. Work that
  never started is not detected.
- **Some reader checks are missing.** Two of the three ICICI card layouts are not
  compared with printed totals, and that reader does not check the closing
  balance. The HDFC and ICICI card readers accept dates outside the statement
  period.
- **Tests do not use Aurora.** The statement writer and the ledger job are tested on PostgreSQL 16, but the
  Data API and the AWS permissions are not.
- **Permanent failures are retried** like temporary ones.
- **A failed migration stops the run.** Later files must then be run manually.
- **The NAT instance is a single point of failure.**
- **One user and one environment.** Storage paths are fixed for one person, and
  some workflows support only the development environment.
- **Unlocked PDFs are stored in S3.** Protection depends on encryption and access
  control.

Earlier design sketches are kept in
[architecture.drawio](assets/architecture.drawio). They include features that
were removed or never built, so this document takes precedence.
