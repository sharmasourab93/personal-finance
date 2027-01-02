# Database migrations

Creates and changes the database, one numbered SQL file at a time.

- **Takes:** the SQL files in [`sql/`](sql).
- **Gives:** the tables and views in Aurora PostgreSQL.
- **Runs as:** a GitHub Actions workflow.

> **Merging a changed SQL file into `dev` runs it on the live database.** A changed file in `sql/quality/` already runs when
> its pull request to `dev` is opened. Read
> [how to change the schema](../../CONTRIBUTING.md#change-the-database-schema) first.

## How it works in brief

```mermaid
flowchart LR
    merge["Merge to dev"] --> select["Select the<br/>changed files"]
    select --> check["Check each file<br/>for dangerous SQL"]
    check --> lock["Lock, and compare<br/>with what was applied"]
    lock --> apply["Apply in one<br/>transaction"]
    apply --> record[("schema_migrations<br/>path and checksum")]
```

Files run in the order of their numbers, across all folders. The first failure stops the run, and the workflow lists the files
that did not run.

## The four schemas

| Folder | Schema | Holds |
|---|---|---|
| [`sql/source/`](sql/source) | `source` | What documents and typed records say |
| [`sql/ledger/`](sql/ledger) | `ledger` | What it means, what is owned, and the gains |
| [`sql/quality/`](sql/quality) | `quality` | Checks of `source` |
| [`sql/analytics/`](sql/analytics) | `analytics` | Views for reading |

## Highlights

- **An applied file never changes.** The runner compares its checksum and refuses an edited one. A change is always a new file.
  Only `quality` can be edited, because it holds checks and is applied again.
- **Stored data is protected.** Only known kinds of statements are accepted, and none of them deletes rows, tables or columns.
- **Risky steps need a review.** A file with an update, a changed column type or procedural code must name it in its first
  comment.

## What is in this folder

| Path | Contents |
|---|---|
| [`deploy.py`](deploy.py) | The runner |
| [`set_logins.py`](set_logins.py) | Sets the passwords of the database roles, in the [logins workflow](../../.github/workflows/deploy-database-logins.yml) |
| [`sql/`](sql) | The migrations, one folder for each schema |
| [`review/`](review) | Queries that a person runs by hand, to find gaps and compare records. They are never deployed. |

## Run and test

```shell
python -m pytest tests/data_auto_deploy  # from the repository root
```

The tests read every migration and refuse dangerous ones. They need `pglast`, and are skipped without it. Do not run
`deploy.py` on your own computer, because it changes the real database.

## Read more

- [Data model](../../docs/data-model.md)
- [Decision 0004: a custom migration runner](../../docs/adr/0004-custom-migration-runner.md)
- [Workflow](../../.github/workflows/deploy-data-schemas.yml)
