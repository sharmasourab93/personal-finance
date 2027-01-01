# 0007: Keep evidence and meaning apart

**Status:** Accepted\
**Date:** 2026-12-30 (#34)

## Context

A statement says that money moved. It does not say why. The reason is an opinion that can be wrong and can change: a rule is
corrected, a person remembers what a payment was for, or a matching record arrives later.

## Decision

Use one schema for each purpose:

- `source` holds what documents and typed records say. Nothing in the ledger changes it.
- `ledger` holds what they mean. Each row points to its evidence, and says who chose the category and why.
- `quality` checks `source`, and `analytics` only reads.

A later match can replace a rule, but nothing replaces a person's decision. Every change is kept in `ledger.decisions`.

## Alternatives

| Option | Why not |
|---|---|
| A category column on the source rows | A correction would change the evidence, and one payment can have several parts |
| Separate databases | Foreign keys and transactions could not connect a meaning to its evidence |
| Replace an alert when its statement arrives | The alert would be lost, and a wrong match could not be undone |

## Consequences

- **Good:** the ledger can be corrected without reading a document again.
- **Good:** every figure can be followed back to a page of a statement.
- **Cost:** a new record shows up in summaries only after a ledger run.
- **Cost:** the views depend on columns of `source`, so the type of such a column cannot change freely.
- **Known gap:** both Lambdas still use the admin login, so the separation is kept by the code and not by the database. The
  logins `bookkeeper_writer` and `ledger_writer` are ready for it.

## Revisit when

A second person uses the system, or reports become too slow for views.

## Evidence

- [Source](../../personal_finance/data-auto-deploy/sql/source), [ledger](../../personal_finance/data-auto-deploy/sql/ledger)
  and [analytics](../../personal_finance/data-auto-deploy/sql/analytics) migrations
- [Data model](../data-model.md)
