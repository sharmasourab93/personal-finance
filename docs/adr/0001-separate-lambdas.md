# 0001: Use separate Lambdas for email and statements

**Status:** Accepted\
**Date:** 2026-12-08 (#7)

## Context

Fetching email and reading statements are different jobs. One works with
Gmail, and the other with the database.

## Decision

Use two Lambdas joined by S3, SNS and SQS. The Email Reader finds messages and
stores their files. BookKeeper reads statements and saves transactions. Each has
only the access that its job needs.

## Alternatives

| Option | Why not |
|---|---|
| One Lambda for everything | Simpler to deploy, but a change to either job would affect both |
| Email Reader calls BookKeeper directly | Fewer parts, but a BookKeeper failure would also become an Email Reader failure |

## Consequences

- **Good:** each part can fail, change and be deployed on its own. A statement can
  be processed again from S3 without Gmail.
- **Cost:** more infrastructure, and a statement has to be traced across several
  services.

## Revisit when

The two parts always change together, or another document source is added.

A third Lambda, the [ledger job](0006-ledger-job.md), was added later. It reads only the database.

## Evidence

- [Email Reader template](../../infra/cfn/email-reader-lambda.yml)
- [BookKeeper template](../../infra/cfn/book-keeper-lambda.yml)
