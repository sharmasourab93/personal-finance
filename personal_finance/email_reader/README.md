# Email Reader

Finds the emails that matter in Gmail, and turns them into files that the rest of the system can read.

- **Takes:** messages in the Gmail labels that a person chose.
- **Gives:** PDFs, and one small JSON file for each alert or investment email, all in S3.
- **Runs as:** an AWS Lambda, on the 1st of each month or when a person starts it.

It is the only module that reads Gmail or knows a PDF password. It never opens the database of statements.

## How it works in brief

```mermaid
flowchart TD
    start["EMAIL_DISCOVERY event"] --> discover["1. Discover<br/>find new messages in each label"]
    gmail["Gmail"] --> discover
    discover --> emails[("DynamoDB<br/>emails and checkpoints")]
    emails -->|"stream"| queue["2. Queue<br/>one task for each email"]
    queue --> work["SQS"]
    work --> extract["3. Extract<br/>unlock the PDF, or read the email"]
    gmail --> extract
    extract --> bucket[("S3")]
```

1. **Discover.** It reads each label from its last checkpoint, and records every new message once.
2. **Queue.** Each new record becomes one task, so that one failed email can be tried again alone.
3. **Extract.** The attached PDF is read and passed on. An alert or investment email becomes JSON with only the fields that are needed.

All three steps are the same Lambda. The kind of event decides which step runs.

## Highlights

- **Safe to repeat:** a message is recorded once, and the same file is never stored twice.
- **Fails visibly:** an unknown alert layout is an error, not a guess. An advert or a one-time password is left out on purpose,
  with a reason.
- **Private:** logs hold reason codes and the message ID of a failed email. They never hold a sender, a subject or a label.

## What is in this folder

| Path | Contents |
|---|---|
| [`lambda_handler.py`](lambda_handler.py) | The entry point. It sends each event to the right step. |
| [`email_discovery.py`](email_discovery.py) | Finds new messages and moves the checkpoint |
| [`extraction_queue.py`](extraction_queue.py) | Sends and reads the tasks |
| [`email_extraction.py`](email_extraction.py) | Exports one email |
| [`execution_context.py`](execution_context.py) | Connects the parts for each step |
| [`gmail/`](gmail) | Login and reading of Gmail |
| [`file_processor/`](file_processor) | Unlocks PDFs, and reads alerts and investment emails |
| [`dynamodb/`](dynamodb) | Records of emails, labels and their checkpoints |
| [`s3/`](s3) | Stores the files |
| [`core/`](core) | Shared models, errors, secrets, and the rules for where each file goes |

## Run and test

```shell
python -m pytest tests/email_reader      # from the repository root
```

The tests use made-up emails, and need no Gmail or AWS access. There is no local version of the whole flow.

**Add a label:** it needs a row in the DynamoDB table of labels, and its password settings in SSM. An alert also needs a
template in [`notification_processor.py`](file_processor/notification_processor.py).

## Read more

- [Architecture: from an email to the database](../../docs/architecture.md#71-from-an-email-to-the-database)
- [Decision 0002: queue each email](../../docs/adr/0002-queued-extraction.md)
- [Email notifications](../../docs/proposals/email-notifications.md), with the fields of the JSON
- [Monitoring](../../docs/monitoring.md#email-reader), with every failure reason
- Infrastructure: [Lambda](../../infra/cfn/email-reader-lambda.yml), [tables](../../infra/cfn/email-reader-tables.yml),
  [secrets](../../infra/cfn/email-reader-secrets.yml)
