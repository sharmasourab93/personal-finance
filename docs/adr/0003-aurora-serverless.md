# 0003: Use Aurora Serverless v2 that pauses when idle

**Status:** Accepted\
**Date:** 2026-12-13 (#10)

## Context

Statements need a relational database with transactions and constraints. The
system is used lightly, so paying for a database that is always running would be
wasteful.

## Decision

Use Aurora PostgreSQL Serverless v2 with a minimum capacity of zero. It pauses
after 5 idle minutes (10 until January 2027, #45). Lambdas reach it through the RDS Data API.

The main reason was low cost for light use.

## Alternatives

| Option | Why not |
|---|---|
| A small, always-on PostgreSQL instance | No resume delay, but it is billed while idle |
| DynamoDB for everything | No idle compute, but duplicate checks and later reporting suit SQL better |

## Consequences

- **Good:** no compute charge while paused. The Data API avoids managing database
  connections from Lambda.
- **Cost:** the first request after a pause has to wait. BookKeeper needs
  readiness checks and returns the message to the queue if the wait is too long.
- **Cost:** storage is still billed while paused, and so are backups larger than
  the free allowance and monthly snapshots older than 7 days.

## Revisit when

The database is busy enough that it rarely pauses, or the resume delay affects
a user.

## Evidence

- [Database template](../../infra/cfn/book-keeper-aurora.yml) and
  [settings](../../infra/params/aurora-bookkeeper.json)
- [Readiness logic](../../personal_finance/book_keeper/database_writer/aurora_client.py)
  and [tests](../../tests/book_keeper/test_aurora_startup.py)
