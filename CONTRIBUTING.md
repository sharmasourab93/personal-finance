# Contributing

This is a personal project with one maintainer. Issues and suggestions are
welcome. The code is not open source, so read the [license](LICENSE) and open
an issue to agree on the change before you write or submit any code.

Report security problems through the [security policy](SECURITY.md), not a
public issue.

## Protect financial data

Never put real statements, email content, account references, balances,
credentials, AWS account IDs or endpoints in a commit, issue, pull request or
log. Use synthetic data in tests and examples.

[`check-sensitive-data.py`](.github/scripts/check-sensitive-data.py) looks for
private files, credentials, long numbers and personal identifiers. It runs on
every pull request. To also run it before each commit, turn on the hook once in
each clone:

```shell
git config core.hooksPath .githooks
```

It reports the file, line and rule, but never the value. If an invented value is
reported, add it to the
[allowlist](.github/sensitive-data-allowlist.txt). It cannot recognise names,
balances or transaction text, so review your changes as well.

## Set up

You need Python 3.14 and pip 25.1 or later. From the repository root, create
and activate a virtual environment:

```shell
python -m venv .venv
source .venv/bin/activate      # macOS and Linux
.venv\Scripts\Activate.ps1     # Windows PowerShell
```

Then install the project and its test dependencies:

```shell
python -m pip install --upgrade pip
python -m pip install -e . --group email-reader-test --group schema-test --group format
```

## Run the tests

The tests use fakes and mocks. They need no AWS or Gmail access, and a test fails
if it tries to use the network.

```shell
python -m pytest                      # everything
python -m pytest tests/book_keeper    # one area
```

- **Not in a fresh clone:** `test_gmail_cli.py` tests two local Gmail helpers
  that Git ignores. It is left out automatically when they are missing.
- **Expected skips:** tests in `test_private_statements.py` that read real
  statements are off by default. Leave them off.
- **Migration checks:** these are skipped if `pglast` is missing. The
  `schema-test` group installs it.

### Offline document identity integration check

Run this separately from pytest on Linux as a non-root user with Python
3.14, the project dependencies, Psycopg 3 and PostgreSQL 16 server tools
already installed. Put the PostgreSQL 16 bin directory on PATH.

```shell
python tests/data_auto_deploy/postgres_identity.py
```

The check creates a temporary cluster under /tmp with TCP disabled. It
applies migrations 0001 through 0013, saves a synthetic legacy statement,
applies the later source, ledger and quality files, and exercises the writer as the
database writer role. It checks both investment review queries.
It uses a private Unix socket and accepts no connection string. It stops
the server on exit. This tests PostgreSQL behaviour only. The Aurora Data
API and deployment permissions still need separate verification.

### Offline ledger check

The ledger job has a check of the same kind, with the same requirements. It applies every migration and runs the
job on invented rows as the `ledger_writer` login.

```shell
python tests/ledger/postgres_ledger.py
```

### On GitHub

The [test workflow](.github/workflows/personal-finance-unittests.yml) uses no AWS
credentials and deploys nothing.

| When | What runs |
|---|---|
| Pull request | The areas it changes. Shared files, such as `pyproject.toml`, run everything. |
| Merge to `dev` | Everything |
| Manual run | Everything |

It also builds the three Lambda packages after their tests, and the PostgreSQL checks above when
their area changes.
`tests-passed` gives the overall result. A new test area must be added to
[`select-test-areas.sh`](.github/scripts/select-test-areas.sh).

## Code conventions

- Use `Decimal` for money, never `float`. Parse statement amounts with
  [`parse_money`](personal_finance/book_keeper/statement_readers/utils/money.py).
- Raise an error when a document is unclear. Do not guess or skip a row.
- Log fixed reason codes, not document content or exception messages. The one exception is
  the file name of a statement in BookKeeper, without its bucket or folder.
- Format Python with isort and then Black. Both are configured in
  [`pyproject.toml`](pyproject.toml), and pull requests must pass both checks.

```shell
python -m isort infra personal_finance tests .github/scripts
python -m black infra personal_finance tests .github/scripts
```

On Windows, first run `$env:PYTHONUTF8 = 1`. Without it, isort skips files that
contain characters such as the rupee sign, and only prints a warning.

## Add a statement reader

To describe a private document, replace its digits and personal details, and
check the result before sharing it. Never post the original file or password
settings.

1. Add a reader under
   [`readers/bank_accounts/`](personal_finance/book_keeper/statement_readers/readers/bank_accounts)
   or [`readers/credit_cards/`](personal_finance/book_keeper/statement_readers/readers/credit_cards)
   that implements the
   [`StatementReader`](personal_finance/book_keeper/statement_readers/readers/statement_reader.py)
   protocol.
2. In `can_read`, identify the statement from its content, never its filename.
   Exactly one reader must match, or the document is rejected.
3. In `read`, reject unrecognized transaction rows and check the results
   against the totals or balances printed on the statement. Bank readers can use
   [`BankStatementBuilder`](personal_finance/book_keeper/statement_readers/readers/bank_accounts/bank_statement_builder.py).
4. Export the reader from its package and register it in
   [`build_default_service`](personal_finance/book_keeper/statement_readers/api.py).
5. Add a synthetic sample to
   [`test_reader_contract.py`](tests/book_keeper/test_reader_contract.py), which
   runs the same checks on every reader. Add separate tests for anything specific
   to the layout, and for a similar document that must be rejected.
6. Add the sample to
   [`test_stored_identity.py`](tests/book_keeper/test_stored_identity.py) and its
   values to `stored_identity.json`. The failing test prints them. Never change
   the values of an existing sample without a migration plan, because stored rows
   depend on them.

Keep an existing `reader_key` unchanged. It is stored with each transaction and
is part of the transaction hash.

## Change the database schema

> **Merging a changed SQL file into `dev` runs it against the live development
> database.** Any push to `dev`, `qa` or `main` that changes a migration starts
> the [schema workflow](.github/workflows/deploy-data-schemas.yml).

- The checks in `sql/quality/` are the exception. A pull request to `dev` deploys them
  before the merge, and an edited file is applied again. The runner allows only views and
  `CREATE TABLE IF NOT EXISTS` there, inside the `quality` schema.
- Use the next free number across all folders, because the runner orders files by number
  and not by folder. `ledger/0030` runs after `source/0029`.
- Never edit an applied migration. The
  [runner](personal_finance/data-auto-deploy/deploy.py) compares checksums and
  rejects changed files. Add a new file with the next number instead.
- Do not include `BEGIN` or `COMMIT`. The runner wraps each file in one
  transaction.
- Do not delete rows, truncate tables, or drop tables or columns. The runner
  rejects direct statements that do this, but it cannot check procedural code
  or dynamic SQL.
- Review anything that can change stored data or hide a change, then name it in
  the opening comment. Tests and the runner refuse the file if this comment does
  not match its contents:

  ```sql
  -- Reviewed: update, column type
  ```

  | Item | Covers | Check that |
  |---|---|---|
  | `update` | `UPDATE`, `MERGE` updates and `ON CONFLICT DO UPDATE` | Only the intended rows change, and their old values are not needed |
  | `column type` | `ALTER COLUMN ... TYPE` | Every stored value converts without losing precision |
  | `procedural code` | `DO`, `CALL`, functions and procedures | The body does not delete or overwrite data, because the runner cannot read it |

- Submit one migration per pull request. If a file fails, the runner stops and
  lists the files that it did not run.
- If a migration fails after merging, a later push will not select it, or the
  files after it, unless they change. The maintainer must run the workflow
  manually with the files that the workflow summary lists.

## Open a pull request

1. Create a branch from `dev` and target `dev`.
2. Keep the pull request to one change. Start its title with the type of change,
   such as `feat:`, `fix:`, `docs:`, `ci:` or `chore:`.
3. Describe what changed and why, how you tested it, and any effect on stored
   data or migrations.
4. Update the documentation in the same pull request if behavior changes.
5. Wait for `tests-passed` to succeed before merging.

Only the maintainer runs deployment workflows.
