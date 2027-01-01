# Agent guide

Emails and documents are read, checked and saved in Aurora PostgreSQL. A ledger then works out what each payment means. The
system runs on real financial data. When code and documentation disagree, trust the code and report it.

The [architecture](docs/architecture.md) explains the design, and each module has a README.

## Hard rules

- **Never open private files:** real documents, local settings and logins. Git ignores all of them. Do not turn on the tests
  that read them.
- **Never write real data** into code, tests, logs, documents or commits. Examples are always made up.
- **Ask before any call to AWS or Gmail.** This includes starting a workflow, and running `deploy.py`, `recover`, `reconcile`,
  `load_prices`, `calculate_gains` or `aurora-tunnel.py`.
- **Ask before you commit, push or merge.** A changed SQL file runs on the live database when it is merged into `dev`, and a
  file in `sql/quality/` already when its pull request is opened.
- **Never edit an applied migration.** Add a new numbered file. Only `sql/quality/` can be edited.
- **Use `Decimal` for money,** and `serialization.py` for database writes. The float in `FinancialTransaction.to_dict` is not
  for saving.
- **Readers fail closed.** Raise on an unknown layout, an unknown row or a wrong total. Never skip a row or guess a value.

## Repository map

| Path | Contents |
|---|---|
| `personal_finance/email_reader/` | Lambda that finds emails and stores their files |
| `personal_finance/book_keeper/` | Lambda that reads the files and saves their rows |
| `personal_finance/ledger/` | Lambda job that fills the ledger, and the gains command. A person starts both today. |
| `personal_finance/nat_switch/` | Lambda that creates the NAT instance before the monthly work, and deletes it after |
| `personal_finance/data-auto-deploy/` | Migration runner and numbered SQL |
| `infra/` | CloudFormation templates and their parameters |
| `.github/` | Workflows and their scripts |
| `docs/` | Architecture, data model, [proposals](docs/proposals.md) and low-level designs |
| `tests/` | One folder for each area |

**Not working yet, so do not describe it as working:** `receipt_readers/`, a dashboard, gains in `analytics`,
`ledger.outside_gains` and `ledger.year_closes`. `source.fund_prices` is on hold until the dashboard: load nothing into it and
build nothing on it.

## Commands

From the repository root, with Python 3.14. [CONTRIBUTING.md](CONTRIBUTING.md#set-up) has the setup.

```shell
python -m pytest                      # everything
python -m pytest tests/ledger         # one area

# Before a pull request. On Windows, set PYTHONUTF8=1 first.
python -m isort infra personal_finance tests .github/scripts
python -m black infra personal_finance tests .github/scripts
python .github/scripts/check-sensitive-data.py
```

Report skipped tests. Without `pglast`, the migration checks do not run.

## Things that are easy to break

**Imports and packages**
- Import `book_keeper...`, never `personal_finance.book_keeper...`.
- Keep the import code at the top of BookKeeper's `lambda_handler.py` first. Its ZIP is flat and needs it.
- The ledger ZIP holds only `ledger/`, so never import `book_keeper` there. Both have an Aurora client: fix a bug in both.
- Lambda dependencies come from the `requirements.txt` of each package, not from `pyproject.toml`.
- `except A, B:` without parentheses is valid in Python 3.14.

**Identity of a statement**
- `transaction_hash` can repeat. Never make it unique or remove rows with it. A row is its statement and `source_row_locator`.
- Do not change `transaction_hash`, `statement_fingerprint` or a `reader_key` without a migration plan. If
  `test_stored_identity.py` fails, fix the code and not `stored_identity.json`.
- A `CONFLICT` needs a person. Never resolve it automatically.

**Delivery and timing**
- Every message can arrive twice, so handlers must be safe to repeat.
- Keep this order: BookKeeper timeout < claim of 125 seconds < visibility timeout of the queue. Keep `MaximumConcurrency` of
  both queues low.
- Never repeat a database write that timed out. It may have succeeded.

**Ledger**
- A stage must be safe to run twice, and never changes what a person decided.
- The runner knows nothing about money. Decisions belong in `matching/` and `categories/`, and all SQL in `storage/`.
- A stage and its `done` mark are saved in one transaction. `runs` is the lock.
- The job cannot delete. So never split a payment twice, and never change the source key of an asset entry, or it counts twice.
- A person adds each asset. The readers in `assets/` have no SQL.
- A check without data says `NOT CHECKED`, never zero differences.
- `LEDGER_RUN` starts on the 25th at 02:45, after the email scans of 02:00. Keep it at least 30 minutes after BookKeeper
  normally finishes.
- Keep the Lambda timeout below the 20 minutes in `storage/run_log.py`.
- A gain with an unknown cost stays empty, never zero. Change `VERSION` in `storage/gains.py` when the method changes.
- `load_prices` never changes a stored price or saves an incomplete download.

**NAT switch**
- It stays outside the VPC and imports no other package of this repository.
- An event names the wanted state. Never add a toggle, because events can arrive twice.
- `NatInstance` in `network.yml` must keep its signal, and the stack its `ActiveEgressMode` output.
- A new queue or Lambda that needs the NAT belongs in `work.py`. Otherwise the NAT can go while it works.
- A new kind of NAT resource needs its rights in `nat-switch-lambda.yml`, because CloudFormation uses the role of the Lambda.

**Monitoring**
- Log a failure as one line: the event `failure`, a fixed reason, the item and the attempt. The ledger uses `log_event`.
- Never log content, a sender, a subject or a label.
- A renamed queue, function, event or field silences its alarm. `tests/monitoring` compares the names.
- `maxReceiveCount` of both queues must equal the `Threshold` of their alarms.
- BookKeeper must not call AWS while it loads.
- A new BookKeeper exception needs an entry in `failure_code`, and in `PERMANENT_FAILURES` if trying again cannot help. Describe
  each new reason in `docs/monitoring.md`.

**Tests**
- `tests/conftest.py` blocks the network. Mock external calls, and never weaken the block.
- `fake_database.py` copies the duplicate rules of migration `0008`. Change both together.
- Do not add `__init__.py` to `tests/book_keeper/`. It would hide the real package.
- A new test area needs an entry in `.github/scripts/select-test-areas.sh`.
- `tests/ledger/postgres_ledger.py` needs Linux and PostgreSQL 16. Pull requests run it, and pytest does not.

## Making changes

- Agree on a plan before you change architecture, schema or behavior.
- Keep changes small. [CONTRIBUTING.md](CONTRIBUTING.md) explains how to add a reader or a migration.
- Update the documentation and [CHANGELOG.md](CHANGELOG.md) with the change.
- Documents are public and short. Leave out internal notes, security details and open defects, and tell the maintainer instead.
- Report what you ran, what was skipped and what you could not verify.
