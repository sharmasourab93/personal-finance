# 0005: Identify statements in several ways, and reject conflicts

**Status:** Accepted\
**Date:** 2026-12-24 (#12)

## Context

The same statement can arrive more than once, under another name or as a
different PDF. Saving it twice would double its transactions and make every total
wrong.

## Decision

Compare each statement with saved ones by filename, content and PDF hash. Link
exact copies to the original. If two versions disagree, reject the new one for
review instead of choosing between them.

The goal is to process each file once and keep its transactions free of
duplicates. Equal rows **within** a statement are kept, because two identical
payments can both be real.

## Alternatives

| Option | Why not |
|---|---|
| Filename only | Misses renamed copies, and treats a corrected statement as a copy |
| PDF hash only | Misses the same statement generated again as a different file |
| Unique transaction hash | Would lose real transactions that happen to match |
| Keep the newest version | Could silently replace correct data |

## Consequences

- **Good:** repeated files do not change totals, and saved data is never replaced
  automatically.
- **Cost:** conflicts need manual review, and there is no screen for it.
- **Cost:** a bank that reuses one filename for different statements causes
  conflicts.

## Revisit when

Conflicts become frequent, or a bank is found to reuse filenames.

## Evidence

- [Migration 0008](../../personal_finance/data-auto-deploy/sql/source/0008_statement_identity_and_message_trace.sql)
- [Database writer](../../personal_finance/book_keeper/database_writer/aurora_writer.py)
  and [tests](../../tests/statement_readers/test_statement_identity.py)
