# 0002: Queue each email for extraction

**Status:** Accepted\
**Date:** 2026-12-12 (#9)

## Context

Discovery can find many emails at once. Downloading and unlocking all of them in
the same run could exceed Lambda's 15-minute limit. Failed emails also needed a
simple way to be retried after a fix.

The first version (#7) ran extraction directly from the DynamoDB stream.

## Decision

Discovery only records each email in DynamoDB. The stream then adds one task per
new email to an SQS queue, and each task is extracted in its own invocation.
A failed task has three attempts, about two minutes apart, and then moves to a
dead-letter queue. It can be returned from the AWS console. Before email alerts were added, a
task had five attempts, 90 minutes apart.

## Alternatives

| Option | Why not |
|---|---|
| Extract directly from the stream | Used first and replaced, because the queue gives a failed email its own retries and a simple way back |
| Extract during discovery | Fewest parts, but one run would have to finish everything within the time limit |
| Send to SQS during discovery | No stream needed, but a crash between saving the email and sending the task could lose the task |

## Consequences

- **Good:** one failed email does not block the others or repeat the Gmail scan.
- **Cost:** more parts to operate. Tasks can arrive twice, so extraction must be
  safe to repeat.

## Revisit when

A workflow service is needed for more steps, or discovery stays small enough to
do everything in one run.

## Evidence

- [Stream and queue handling](../../personal_finance/email_reader/lambda_handler.py)
- [Queue settings](../../infra/cfn/email-reader-lambda.yml)
- [Pipeline tests](../../tests/email_reader/test_pipeline_integration.py)
