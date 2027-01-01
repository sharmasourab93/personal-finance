# Agent guide

Personal finance ingestion: Gmail statements are extracted, validated and saved
to Aurora PostgreSQL. The pipeline runs against real financial data. When code
and documentation disagree, trust the code and report the mismatch.

## Hard rules

- **Never open private files.** This covers `financial_data/`, any
  `config.json`, `client_secret_*` files and `email_labels.seed.json`. Do not
  set `PERSONAL_FINANCE_PRIVATE_TESTS`.
- **Never write sensitive values** to code, fixtures, logs, documents or
  commits. This includes account references, balances, transaction text, email
  addresses, credentials, AWS account IDs, resource IDs and endpoints.
- **Do not deploy or call AWS or Gmail without explicit approval.** This
  includes dispatching workflows and running `deploy.py`,
  `book_keeper.recover`, `book_keeper.reconcile`, `ledger.load_prices`,
  `ledger.calculate_gains` or `aurora-tunnel.py`.
- **Do not commit, push or merge unless asked.** A push to `dev`, `qa` or
  `main` that changes `personal_finance/data-auto-deploy/sql/**/*.sql` runs
  migrations on a live database. A pull request to `dev` that changes
  `sql/quality/*.sql` also deploys those files.
- **Never edit an applied migration.** Add a new numbered file. Only
  `sql/quality/` can be edited, because it holds checks and is applied again.
- **Use `Decimal` for money.** The float conversion in
  `FinancialTransaction.to_dict` is for the API payload only. Database writes
  use `serialization.py`, which keeps exact values.
- **Readers fail closed.** Raise on unknown layouts, unrecognized rows and
  totals that do not match. Never skip a row or guess a value.

## Repository map

| Path | Contents |
|---|---|
| `personal_finance/email_reader/` | Lambda for Gmail discovery, stream dispatch and extraction |
| `personal_finance/book_keeper/` | Lambda that parses statement PDFs and writes to Aurora |
| `personal_finance/ledger/` | Lambda job that fills the `ledger` schema, and the command that calculates gains. Live on `dev`. The monthly schedule of the ledger is not on yet. A person starts the gains command. |
| `personal_finance/data-auto-deploy/` | Migration runner and ordered SQL |
| `infra/cfn/`, `infra/params/` | CloudFormation templates and their parameters |
| `.github/scripts/`, `.github/workflows/` | Tests, Lambda builds and deployments |
| `docs/` | Architecture, data model and [proposals](docs/proposals.md). `docs/lld/` has the low-level designs of the ledger and the gains. |
| `tests/` | One folder for each area: `book_keeper`, `email_reader`, `ledger`, `data_auto_deploy`, `monitoring` and `privacy` |

`book_keeper/receipt_readers/` is not implemented. `ledger.outside_gains` and `ledger.year_closes` are empty, and
the views in `sql/analytics/` do not show gains yet. There is no dashboard. Do not describe these as working.
`source.fund_prices` is on hold: do not load more prices or build on it before the dashboard.

## Commands

Run from the repository root with Python 3.14. Setup is in
[CONTRIBUTING.md](CONTRIBUTING.md#set-up).

```shell
# All tests
python -m pytest

# By area
python -m pytest tests/email_reader
python -m pytest tests/book_keeper
python -m pytest tests/ledger
python -m pytest tests/data_auto_deploy
python -m pytest tests/monitoring
python -m pytest tests/privacy

# Formatting, which pull requests must pass. On Windows, set PYTHONUTF8=1 first.
python -m isort infra personal_finance tests .github/scripts
python -m black infra personal_finance tests .github/scripts

# Look for sensitive data in staged and committed files
python .github/scripts/check-sensitive-data.py
```

If `test_migration_safety.py` is skipped, `pglast` is missing and the migration
checks did not run. Report skipped tests.

`personal-finance-unittests.yml` runs the affected areas on pull requests, and
everything on merges to `dev` and manual runs.

## Things that are easy to break

**Imports and packaging**
- `personal_finance/` is the source root. Import `book_keeper...` and
  `email_reader...`, never `personal_finance.book_keeper...`.
- The BookKeeper ZIP is flattened. The import code at the top of its
  `lambda_handler.py` restores the package name, so keep it first.
- Lambda dependencies come from each package's `requirements.txt`, not
  `pyproject.toml`.
- `except A, B:` without parentheses is valid in Python 3.14. Do not "fix" it.

**Statement identity**
- `transaction_hash` can legitimately repeat. Do not make it unique or use it
  to remove rows. A row is identified by its statement and
  `source_row_locator`.
- Do not change `transaction_hash`, `statement_fingerprint` or an existing
  `reader_key` without a migration plan. Stored rows depend on them, and
  migration `0008` contains a matching SQL version of the fingerprint.
  `tests/book_keeper/test_stored_identity.py` pins these values. If it fails, fix
  the code instead of updating `stored_identity.json`.
- `CONFLICT` from `source.prepare_statement` means a person must review the
  statement. Do not resolve it automatically.

**Delivery and timing**
- SQS and DynamoDB Streams can deliver more than once. Keep handlers safe to
  repeat.
- Keep the statement lease (125 seconds, in `aurora_writer.py`) longer than the
  BookKeeper timeout, and the queue visibility timeout longer than the lease. AWS
  recommends six times the Lambda timeout. Ours is shorter on purpose, to finish three
  attempts within ten minutes. This needs `MaximumConcurrency` of both queues to stay well
  below the ten functions that the account can run at once.
- Do not retry a database write that timed out. It may have succeeded.

**Tests**
- `tests/conftest.py` blocks network access. Mock external calls, and do not
  weaken the block.
- `tests/book_keeper/fake_database.py` copies the duplicate rules in migration
  `0008`. If a new migration changes those rules, update both.
- Do not add `__init__.py` to `tests/book_keeper/`. It would hide the real
  `book_keeper` package.
- A new test area also needs an entry in
  `.github/scripts/select-test-areas.sh`.

**Ledger job**
- A stage must be safe to run twice, and must never change a row that a person decided.
- The runner knows nothing about money. Decisions belong in `matching/` and `categories/`, and all SQL in
  `storage/`.
- `runs` is the lock and the resume point. A stage and its `done` mark are saved in one transaction. This is
  why a stage can be tried again after a timeout.
- `match_income_and_loan` splits a loan instalment into parts, once. The job cannot delete, so it must never split a
  payment that already has parts.
- A check without data must say `NOT CHECKED` in `ledger.v_checks`, never zero differences.
- `ledger/assets/` holds pure readers without SQL. The job never creates an asset. A person adds it with the
  identifiers that the readers use, such as an ISIN, `metal:gold:22` or `bond:CODE`.
- Do not change the source key of an asset entry. The job cannot delete, so a new key counts the asset twice.
- Keep `LEDGER_RUN` off in `infra/params/email-discovery-schedules.json` until a person has checked two months.
- Keep the Lambda timeout below the 20 minutes in `storage/run_log.py`.
- A person starts `ledger.load_prices`. It must never change a stored price or save an incomplete download.
- A person starts `ledger.calculate_gains`. An unknown cost has no gain, and is never zero. Change `VERSION` in
  `storage/gains.py` when the method changes. Old calculations are kept.
- Log with `log_event` from `ledger/logs.py`: counts, fixed codes and durations only.
- The ledger ZIP holds only `ledger/`, so never import `book_keeper` there. Its Aurora client,
  `storage/aurora.py`, began as a copy of the one in BookKeeper. Check both when you fix a bug in one.
- `python tests/ledger/postgres_ledger.py` tests the SQL on a real PostgreSQL 16, on Linux only. pytest does not
  run it, but pull requests do.

**Monitoring**
- The code only logs a failure, as one line with the event `failure`, a fixed reason, the item and the attempt. The
  alarms in `infra/cfn/monitoring.yml` search for these lines, and for `ledger_stage_failed` and `ledger_start_failed`.
- `maxReceiveCount` of both queues and the `Threshold` of their failure alarms must be equal.
- Describe a new reason in `docs/monitoring.md`.
- BookKeeper must not call AWS while it loads. A failure there cannot name its file, and its alarm has no reason.
- A renamed queue, function, log event or field leaves its alarm silent. `tests/monitoring` compares the names.

**Boundaries**
- Only the Email Reader unlocks PDFs. BookKeeper expects unlocked files.
- Log fixed reason codes. The exceptions are the file name of a document in BookKeeper, without its bucket or folder,
  and the Gmail message ID of a failed email in the Email Reader. Never log a sender, a subject or a label.
- New exceptions in BookKeeper need an entry in `failure_code`, and a decision on whether they belong in
  `PERMANENT_FAILURES`.

## Making changes

- Agree on a plan before changing architecture, schema or behavior.
- Keep changes small and leave unrelated formatting alone.
- Follow [CONTRIBUTING.md](CONTRIBUTING.md) to add a reader or migration.
- Update the documentation and [CHANGELOG.md](CHANGELOG.md) with the change.
- Report what you ran, what was skipped and what you could not verify.
