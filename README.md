<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="Personal Finance" src="docs/assets/logo-light.svg" width="440">
  </picture>
</h1>

<h3 align="center">Every rupee, counted once</h3>

<p align="center">
  <a href="https://github.com/sharmasourab93/personal-finance/actions/workflows/personal-finance-unittests.yml?query=branch%3Adev"><img alt="Tests" src="https://img.shields.io/github/actions/workflow/status/sharmasourab93/personal-finance/personal-finance-unittests.yml?branch=dev&amp;label=tests&amp;logo=github"></a>
  <a href="https://github.com/sharmasourab93/personal-finance/actions/workflows/personal-finance-unittests.yml?query=branch%3Adev"><img alt="Coverage" src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fsharmasourab93%2Fpersonal-finance%2Fbadges%2Fcoverage.json"></a>
  <a href="pyproject.toml"><img alt="Python 3.14" src="https://img.shields.io/badge/python-3.14-3776AB?logo=python&amp;logoColor=white"></a>
  <a href="docs/data-model.md"><img alt="PostgreSQL 17" src="https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&amp;logoColor=white"></a>
  <a href="docs/architecture.md#8-where-it-runs"><img alt="AWS serverless" src="https://img.shields.io/badge/AWS-serverless-FF9900"></a>
  <a href="https://github.com/psf/black"><img alt="Code style: Black" src="https://img.shields.io/badge/code%20style-black-000000"></a>
  <a href="https://pycqa.github.io/isort/"><img alt="Imports: isort" src="https://img.shields.io/badge/imports-isort-1674B1"></a>
  <a href="LICENSE"><img alt="License: all rights reserved" src="https://img.shields.io/badge/license-all%20rights%20reserved-lightgrey"></a>
</p>

> You spend ₹4,000 on a credit card, then pay the card bill from your bank. That is two documents and two debits, but only
> **one expense**.

Now add email alerts for the same payments, statements that arrive twice, refunds, transfers between your own accounts, and
a different PDF layout for every bank. This system turns all of it into one PostgreSQL ledger, where a payment counts once,
traces back to its evidence, and says who decided what it means.

It is event-driven and serverless on AWS, and runs on one person's real financial data.

**2,400+ tests without network access** · **64 ordered migrations** · **8 decision records** · **a database that pauses when
idle**

## The design in one picture

```mermaid
flowchart TD
    gmail["Gmail"] --> collect
    subgraph collect["1. Collect"]
        direction LR
        reader["Email Reader<br/>finds documents"] --> bucket[("S3<br/>documents")]
    end
    collect -->|"SNS and SQS"| save
    subgraph save["2. Save the evidence"]
        direction LR
        keeper["BookKeeper<br/>reads and checks"] --> source[("source<br/>what documents say")]
    end
    save --> explain
    subgraph explain["3. Explain it"]
        direction LR
        job["Ledger job<br/>matches and sorts"] --> ledger[("ledger<br/>what it means")]
        person["Person<br/>has the last word"] -.-> ledger
    end
    explain --> views["Views<br/>months, years, holdings"]
```

**One rule shapes everything: evidence is never changed.** What a document said stays in `source`. What it means is an
opinion that can be wrong, so it lives in `ledger`, where it can be corrected without reading a document again.

The modules never call each other. They meet only through files, queues and the database, so each can fail, retry and be
deployed on its own.

## What can go wrong, and what the design does

| Problem | Answer | Proof |
|---|---|---|
| A queue delivers a file twice, or a worker dies halfway | A worker claims the document for 125 seconds. Its rows and the finished claim are saved in one transaction. | [Writer](personal_finance/book_keeper/database_writer/aurora_writer.py) |
| The same statement arrives again as a different PDF | It is compared by name, content and hash. A copy is linked to the original, and a conflict waits for a person. | [Decision 0005](docs/adr/0005-statement-identity.md) |
| A bank changes its layout | Exactly one reader must recognise a document. Otherwise it is rejected, never guessed or saved in part. | [Registry](personal_finance/book_keeper/statement_readers/registry/reader_registry.py) |
| The ledger job stops at stage 6 of 10 | Each stage is saved together with its `done` mark, so the next run continues at stage 6. | [Runner](personal_finance/ledger/runner.py) |
| The text of a payment is misleading | Matching with other records comes before text rules. Two possible matches wait for a person. | [Ledger design](docs/lld/ledger.md) |
| A refactor would make saved documents look new | Tests pin the identities that stored rows depend on. | [Test](tests/book_keeper/test_stored_identity.py) |
| A migration would delete financial data | The SQL is parsed first, and statements that delete stored data are refused. | [Migration runner](personal_finance/data-auto-deploy/deploy.py) |

## Decisions and what they cost

| Decision | Why | Cost |
|---|---|---|
| [Aurora that pauses](docs/adr/0003-aurora-serverless.md), not an always-on database | No compute charge while idle, and still transactions and constraints | The first request after a pause waits |
| [A ledger job](docs/adr/0006-ledger-job.md), not sorting each payment on arrival | The other half of a match often arrives weeks later | The ledger is only as fresh as its last run |
| [A custom migration runner](docs/adr/0004-custom-migration-runner.md), not Flyway or Alembic | It works through the RDS Data API and can refuse unsafe SQL | It must be maintained here, and does less |
| [Gains by command](docs/adr/0008-gains-by-hand.md), not by event | One corrected purchase can change many gains, so a person sees the result before it is saved | Gains are not up to date by themselves |

All [decision records](docs/adr/README.md) list the rejected alternatives and when to revisit the choice.

## What would change at a larger scale

The system is sized for one user on purpose. These are the limits that growth would reach:

- **Many users:** each needs their own sign-in and separate data. Today, storage paths and tables do not separate users, and
  the limits of Gmail slow down large scans.
- **High availability:** one NAT instance is cheap, but a single point of failure.
- **A busy database:** pausing saves nothing once the database is rarely idle.
- **A ledger that is always current:** one job that reads everything new would no longer fit.

## Where to look

| Time | Read |
|---|---|
| **2 minutes** | [Decision 0007](docs/adr/0007-evidence-and-meaning-apart.md): why evidence and meaning are apart |
| **10 minutes** | [Architecture](docs/architecture.md): requirements, flows, failures and trade-offs |
| **30 minutes** | The [ledger design](docs/lld/ledger.md), then its [runner](personal_finance/ledger/runner.py) and [tests](tests/ledger/test_runner.py) |

The [documentation guide](docs/README.md) lists everything else, including the [data model](docs/data-model.md) and
[monitoring](docs/monitoring.md).

## Run the tests

You need Python 3.14 and pip 25.1 or later. In a virtual environment, from the repository root:

```shell
python -m pip install -e . --group email-reader-test --group schema-test
python -m pytest
```

No AWS or Gmail access is needed: a test that tries to reach the network fails. There is no local version of the full
pipeline. [CONTRIBUTING.md](CONTRIBUTING.md) covers the setup and how to add a bank.

## Status

- **Works today:** bank, card, investment, pension and salary documents, payment alerts, the ledger, and the cost and gain of
  each sale.
- **Next:** a dashboard. Yearly tax figures and messages from alarms are [planned](docs/proposals.md).
- **Limits:** one user, one mailbox and one environment. See the
  [known limitations](docs/architecture.md#14-known-limitations).

**Built with** Python, AWS Lambda, SQS, SNS, EventBridge, DynamoDB, S3, Aurora PostgreSQL, CloudWatch, CloudFormation and
GitHub Actions.

## License

All rights reserved. The code is published for viewing and reference only. See [LICENSE](LICENSE).
