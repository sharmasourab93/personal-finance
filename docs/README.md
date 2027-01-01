# Documentation

Start with the [project README](../README.md) for a one-page introduction.

| Read | For | Time |
|---|---|---|
| [Architecture](architecture.md) | The high-level design: entities, modules, technologies, flows, monitoring and trade-offs | 10 minutes |
| [Data model](data-model.md) | What is stored, and how duplicates and bad data are prevented | 8 minutes |
| [Monitoring](monitoring.md) | The alarms, the dashboard and what to do when one is red | 3 minutes |
| [Architecture decisions](adr/README.md) | Why the main choices were made, and what they cost | 2 minutes each |
| [Roadmap](roadmap.md) | What has been built, and what comes next | 2 minutes |
| [Proposals](proposals.md) | What is live, what comes next, and what is only an idea | 4 minutes |
| [Ledger in detail](lld/ledger.md) | Low-level design: stages, matching, open records and runs | Optional |
| [Gains in detail](lld/investment-gains.md) | Low-level design: rules, steps and reasons | Optional |

**Short on time?** Read sections 1 to 7 of the architecture, then
[decision 0007](adr/0007-evidence-and-meaning-apart.md).

## The modules

Each module has its own introduction:

- [Email Reader](../personal_finance/email_reader/README.md): finds emails and stores their files
- [BookKeeper](../personal_finance/book_keeper/README.md): reads the files and saves their rows
- [Ledger](../personal_finance/ledger/README.md): works out what each payment means, and calculates the gains
- [Database migrations](../personal_finance/data-auto-deploy/README.md): create and change the tables

## Working on the project

- [Contributing guide](../CONTRIBUTING.md)
- [Security policy](../SECURITY.md)
- [Changelog](../CHANGELOG.md)

Update these documents in the same pull request as the change they describe.
