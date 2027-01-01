# 0008: Calculate gains with a command that a person starts

**Status:** Accepted\
**Date:** 2027-01-01 (#55)

## Context

The gain of a sale depends on every purchase before it, so one corrected row can change many gains. The figures go to a tax
adviser, so an approved result must not change silently. They are needed a few times a year.

## Decision

Use a command, `python -m ledger.calculate_gains`, that a person starts after a ledger run.

- It calculates everything again each time, first bought and first sold for each account.
- Without `--save` it only shows the result.
- It saves a complete new calculation when the result changed, and never changes an old one.

It is not driven by events. A Lambda that a person starts can follow for the yearly tax file.

## Alternatives

| Option | Why not |
|---|---|
| An eleventh stage of the ledger job | Gains are needed when somebody looks at a year, not after each run, and nobody would see the result before it is saved |
| Calculate when a sale arrives | An older purchase can be added or corrected later, so the result would be wrong without notice |
| Copy the gains of the brokers | Each broker sees only its own side |

## Consequences

- **Good:** each calculation can be compared with the one before it, and a closed year keeps the one that was approved.
- **Cost:** gains are out of date until someone starts the command.
- **Cost:** it runs on a person's computer, not in AWS.

## Revisit when

Gains become part of the monthly summaries, or the tax file is built.

## Evidence

- [Command](../../personal_finance/ledger/calculate_gains.py), [calculation](../../personal_finance/ledger/gains) and
  [tests](../../tests/ledger/test_gains.py)
- [Investment gains](../lld/investment-gains.md)
