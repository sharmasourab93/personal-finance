# BookKeeper

Reads each stored document, checks it, and saves what it says in the database. Once.

- **Takes:** a file that arrived in S3: a statement, a contract note, a salary slip, or the JSON of an email.
- **Gives:** checked rows in the `source` schema of Aurora PostgreSQL.
- **Runs as:** an AWS Lambda, each time a file arrives.

It saves what a document says, and nothing more. What a payment means is the work of the [ledger](../ledger).

## How it works in brief

```mermaid
flowchart TD
    bucket[("S3")] -->|"SNS and SQS"| claim["1. Claim the document"]
    claim --> read["2. Read it<br/>exactly one reader must match"]
    read --> check["3. Check rows and totals"]
    check --> compare{"4. Seen before?"}
    compare -->|"new"| save["Save all rows together"]
    compare -->|"exact copy"| link["Link to the original"]
    compare -->|"differs"| review["Refuse, for a person to review"]
    save --> aurora[("Aurora: source")]
    link --> aurora
```

If one row is unclear, **the whole document is refused and none of its rows are saved.** A missing statement is easy to see, and
a missing row is not. The file stays in S3, so it can be read again after the reader is fixed.

## Highlights

- **Each layout has its own reader.** It recognises a document by its content, not by its file name.
- **Saved once:** the same document is found again by its file name or document key, its content and its PDF hash.
- **All or nothing:** a document and its rows are saved in one database transaction.
- **Exact money:** amounts are `Decimal`, and never pass through a float.
- **Private:** logs hold reason codes and the file name, never the content.

## What is in this folder

| Path | Contents |
|---|---|
| [`lambda_handler.py`](lambda_handler.py) | The entry point |
| [`book_keeper.py`](book_keeper.py) | The workflow: claim, read, save, and the reason of a failure |
| [`notifications.py`](notifications.py) | Reads the queue message that names the file |
| [`statement_readers/`](statement_readers) | Opens PDFs, selects the reader and returns its rows |
| [`statement_readers/readers/`](statement_readers/readers) | One reader for each layout |
| [`notification_readers/`](notification_readers) | Reads the JSON of an alert |
| [`investments/`](investments) | Records and checks for investments, pension and salary, and the investment emails |
| [`database_writer/`](database_writer) | The Aurora client, claims, duplicates and saving |
| `receipt_readers/` | Empty. Reading receipts is not built. |

Commands that only the maintainer runs, because they use real data:

| Command | Use |
|---|---|
| [`upload_salary.py`](upload_salary.py) | Checks salary slips on a computer, then uploads them |
| [`recover.py`](recover.py) | Reads one failed statement again after a review |
| [`reconcile.py`](reconcile.py) | Was written once, to remove exact copies from before duplicates were detected |

## Run and test

```shell
python -m pytest tests/book_keeper       # from the repository root
```

The tests use made-up documents and a copy of the database rules. A second check runs the SQL on a
[real PostgreSQL](../../CONTRIBUTING.md#offline-document-identity-integration-check).

**Add a reader:** follow [the steps in the contributing guide](../../CONTRIBUTING.md#add-a-statement-reader).

## Read more

- [Architecture: saving a document once](../../docs/architecture.md#72-saving-a-document-once)
- [Data model: source](../../docs/data-model.md#2-source-what-the-documents-say)
- [Decision 0005: statement identity](../../docs/adr/0005-statement-identity.md)
- [Monitoring](../../docs/monitoring.md#bookkeeper), with every failure reason
- Infrastructure: [Lambda](../../infra/cfn/book-keeper-lambda.yml), [database](../../infra/cfn/book-keeper-aurora.yml)
