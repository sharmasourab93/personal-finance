# 0001: Use separate Lambdas for email and statements

**Status:** Accepted\
**Date:** 2026-12-08 (#7)

## Context

Fetching email and reading statements are different jobs. One needs Gmail
credentials and PDF passwords. The other needs access to the database.

## Decision

Use two Lambdas joined by S3, SNS and SQS. The Email Reader finds messages and
unlocks PDFs. BookKeeper reads statements and saves transactions.

Each has only the access its job needs. BookKeeper originally handled PDF
passwords too, and that code was removed in #12.

## Alternatives

| Option | Why not |
|---|---|
| One Lambda for everything | Simpler to deploy, but one function would hold every credential and a change to either job would affect both |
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

- [Email Reader permissions](../../infra/cfn/email-reader-lambda.yml)
- [BookKeeper permissions](../../infra/cfn/book-keeper-lambda.yml)
