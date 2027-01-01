# Personal Finance

Bank and credit card statements arrive by email as PDFs, each with its own
layout and often a password. This project collects them from Gmail, extracts and
checks the transactions, and saves them to a PostgreSQL database without saving
the same statement twice.

- **Works today:** the pipeline is deployed on AWS and processes real statements
  for one person, from four banks and four credit card issuers. Discovery is
  started manually.
- **Built, not deployed:** scheduled discovery.
- **Planned:** investment statements, transaction alerts, a
  ledger and reporting.

## Getting started

You need Python 3.14 and pip 25.1 or later. In a virtual environment, from the
repository root:

```shell
python -m pip install -e . --group email-reader-test --group schema-test
python -m pytest
```

The tests need no AWS or Gmail access, and GitHub Actions runs them on pull
requests. There is no local version of the full pipeline.
[CONTRIBUTING.md](CONTRIBUTING.md) covers setup and testing.

## Highlights

- **Safe to retry:** repeated deliveries do not save a statement twice.
- **Strict parsing:** unclear statements are rejected, not guessed. Most readers
  also compare transactions with the printed totals or balances.
- **Careful with duplicates:** copies are linked to the original, and conflicting
  versions are rejected for review.
- **Low idle cost:** the database can pause when nothing is running.

**Built with** Python 3.14, AWS Lambda, DynamoDB, S3, SNS, SQS, Aurora
PostgreSQL, CloudFormation and GitHub Actions.

## Documentation

- [Documentation guide](docs/README.md)
- [Architecture](docs/architecture.md)
- [Data model](docs/data-model.md)
- [Architecture decisions](docs/adr/README.md)
- [Roadmap](docs/roadmap.md)
- [Contributing guide](CONTRIBUTING.md)
- [Security policy](SECURITY.md)
- [Changelog](CHANGELOG.md)

## How it works in brief

The Email Reader finds new messages, unlocks their PDFs and stores them in S3.
Each new statement notifies BookKeeper, which checks the transactions and saves
them to Aurora PostgreSQL.

```mermaid
flowchart TD
    trigger["Manual EMAIL_DISCOVERY event"] --> discover

    subgraph reader["Email Reader Lambda"]
        discover["Discover messages"]
        dispatch["Queue extraction"]
        extract["Unlock and export"]
    end

    gmail["Gmail"] --> discover
    gmail --> extract
    discover --> emails[("DynamoDB: EmailTransactions")]
    emails -->|"DynamoDB Streams"| dispatch
    dispatch --> work["SQS: extraction queue"]
    work --> extract
    extract --> bucket[("S3: versioned bucket")]
    bucket -->|"Statement PDFs only"| topic["SNS topic"]
    topic --> intake["SQS: ingestion queue"]
    intake --> keeper["BookKeeper Lambda"]
    bucket --> keeper
    keeper -->|"RDS Data API"| aurora[("Aurora PostgreSQL")]
```

See [Architecture](docs/architecture.md) for the design, its trade-offs and links
to the code.

## Limitations

[Alarms](docs/monitoring.md) send no messages yet, and two ICICI card layouts are not
compared with printed totals. See the [full list](docs/architecture.md#known-limitations).

## License

All rights reserved. The code is published for viewing and reference only. See
[LICENSE](LICENSE).
