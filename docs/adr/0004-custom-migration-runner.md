# 0004: Use a custom migration runner

**Status:** Accepted\
**Date:** 2026-12-13 (#10). Change tracking was added in #12.

## Context

Database changes need to be applied in order, from GitHub Actions, to a private
database that holds real financial data.

## Decision

Use a small Python script that runs numbered SQL files through the RDS Data API.
It was the easiest option at the time. It now records a checksum for each file,
takes a database lock and rejects statements that would delete stored data.

## Alternatives

| Option | Why not |
|---|---|
| Alembic | Mature, but built around SQLAlchemy, which this project does not use |
| Flyway | Mature and SQL-based, but needs a direct database connection, and the database is private |

## Consequences

- **Good:** works through the Data API, and the safety checks fit this project.
- **Cost:** it has to be maintained here, and has fewer features than either
  alternative.
- **Failures:** the runner stops at the first file that fails. A later push does
  not select the remaining files, so the maintainer must run them manually.
- **Known gap:** the safety checks do not cover procedural code or dynamic SQL.
  The runner only requires a comment that records their review.

## Revisit when

Rollbacks or several environments are needed, or maintaining the script takes
more effort than adopting a standard tool.

## Evidence

- [Runner](../../personal_finance/data-auto-deploy/deploy.py) and
  [tests](../../tests/data_auto_deploy/test_migration_safety.py)
- [Workflow](../../.github/workflows/deploy-data-schemas.yml)
