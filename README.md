# Personal Finance

Bank, card and investment documents arrive by email, each with its own layout
and often a password. This project collects them from Gmail, checks them, saves
each one once in PostgreSQL, and works out what every payment means.

- **Works today, on AWS:** statements and alerts of popular Indian banks and credit
  cards, and investment, pension and salary documents. A monthly schedule
  collects them. A ledger matches transfers, salary, refunds
  and investments, so that nothing is counted twice.
- **Not on a schedule yet:** the ledger, which will run on the 15th of each month.
- **Started by hand:** the calculation of investment gains.
- **Not built:** a dashboard, yearly figures for taxes, and messages when
  something fails. The dashboard is next. See the [proposals](docs/proposals.md).

It runs for one person, in one environment.

## How it works in brief

```mermaid
flowchart LR
    gmail["Gmail"] --> reader["Email Reader<br/>finds documents"]
    reader --> bucket[("S3<br/>documents")]
    bucket --> keeper["BookKeeper<br/>reads and checks"]
    keeper --> source[("source<br/>what documents say")]
    source --> job["Ledger job<br/>matches and sorts"]
    job --> ledger[("ledger<br/>what it means")]
    ledger --> gains["Gains command<br/>cost and gain of each sale"]
    gains --> ledger
    ledger --> views["Views<br/>months, years, holdings"]
```

1. **Collect.** The Email Reader finds new messages and collects their documents in S3.
2. **Save.** Each new file starts BookKeeper, which checks it and saves its rows.
3. **Explain.** The ledger job matches records with each other, then applies approved rules.
4. **Calculate.** A command works out the cost and gain of each sale.

See [Architecture](docs/architecture.md) for the design, its trade-offs and links
to the code.

## Highlights

- **Safe to retry:** repeated deliveries do not save a statement twice, and a
  ledger run continues where it stopped.
- **Strict parsing:** unclear documents are rejected, not guessed. Most readers
  also compare transactions with the printed totals or balances.
- **Evidence stays:** what a document said is never changed. What it means is
  kept apart, with who decided it and why.
- **Careful with duplicates:** copies are linked to the original, and conflicting
  versions are rejected for review.
- **Low idle cost:** the database pauses when nothing is running.

**Built with** Python 3.14, AWS Lambda, EventBridge, DynamoDB, S3, SNS, SQS,
Aurora PostgreSQL, CloudWatch, CloudFormation and GitHub Actions.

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

## Documentation

- [Documentation guide](docs/README.md)
- [Architecture](docs/architecture.md)
- [Data model](docs/data-model.md)
- Modules: [Email Reader](personal_finance/email_reader/README.md),
  [BookKeeper](personal_finance/book_keeper/README.md),
  [Ledger](personal_finance/ledger/README.md) and
  [Database migrations](personal_finance/data-auto-deploy/README.md)
- [Monitoring](docs/monitoring.md)
- [Architecture decisions](docs/adr/README.md)
- Low-level design: [ledger](docs/lld/ledger.md) and [gains](docs/lld/investment-gains.md)
- [Roadmap](docs/roadmap.md) and [proposals](docs/proposals.md)
- [Contributing guide](CONTRIBUTING.md)
- [Security policy](SECURITY.md)
- [Changelog](CHANGELOG.md)

## Limitations

The system is built for one user and one Gmail account, and its
[alarms](docs/monitoring.md) send no messages yet. See the [full list](docs/architecture.md#14-known-limitations).

## License

All rights reserved. The code is published for viewing and reference only. See
[LICENSE](LICENSE).
