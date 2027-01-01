# Ledger

Works out what each payment means, what is owned, and what each sale gained.

- **Takes:** the rows in `source`, and the rules, accounts and decisions of a person.
- **Gives:** the `ledger` schema: each transaction with its category, its links, the assets and the gains.
- **Runs as:** an AWS Lambda for the ledger, and a command for the gains.

Adding up bank and card rows counts some money twice: a purchase on a card, and then the payment of that card. The ledger
matches such records with each other, so that each payment counts once. It never changes `source`.

## How it works in brief

```mermaid
flowchart LR
    source[("source")] --> rows["1. Add<br/>new rows"]
    rows --> match["2 to 6. Match<br/>dues, transfers, salary,<br/>loan, assets, refunds"]
    match --> sort["7 to 9. Sort<br/>rules, cash,<br/>likely type"]
    sort --> check["10. Check"]
    check --> ledger[("ledger")]
    ledger --> gains["Gains command"]
    gains --> ledger
```

- **The ledger job** works through ten stages. It is made to run on the 15th of each month. That schedule is not on yet, so a
  person sends the event.
- **The gains command** calculates the cost and gain of each sale: the units that were bought first are sold first.

## Highlights

- **A person always wins:** the job never changes a decision of a person.
- **Matching comes before rules,** because the text of a payment can mislead.
- **Safe to stop:** each stage is saved as a whole, and the next start continues where a run stopped.
- **Honest about gaps:** what is unknown says `not_sure`, a sale without a known cost has a reason instead of a gain, and a check
  without data says `NOT CHECKED`.
- **Private:** logs hold counts, reason codes and durations only.

## What is in this folder

| Path | Contents |
|---|---|
| [`lambda_handler.py`](lambda_handler.py) | The entry point of the job |
| [`runner.py`](runner.py) | Order, lock, resume and retries. It knows nothing about money. |
| [`stages/`](stages) | One small class for each stage |
| [`matching/`](matching) | Compares records and returns pairs, without a database |
| [`categories/`](categories) | Rules and likely types, without a database |
| [`assets/`](assets) | One reader for each kind of asset |
| [`gains/`](gains) | The calculation of gains, without a database |
| [`storage/`](storage) | All SQL, and nothing else |
| [`calculate_gains.py`](calculate_gains.py) | The gains command |
| [`load_prices.py`](load_prices.py), [`prices/`](prices) | Loads official fund prices. **On hold** until the dashboard is built. |

## Run and test

```shell
python -m pytest tests/ledger            # from the repository root
```

A second check runs the whole job on a [real PostgreSQL](../../CONTRIBUTING.md#offline-ledger-check) with made-up rows.

**Start the job:** send `LEDGER_CHECK`, which saves nothing, or `LEDGER_RUN` with the workflow **Invoke Scheduled Event**.

**Calculate the gains** after a ledger run, from `personal_finance/`, with AWS credentials and `AURORA_CONNECTION`. The screen
shows private totals.

```shell
python -m ledger.calculate_gains         # shows the result and saves nothing
python -m ledger.calculate_gains --save
```

## Read more

- [Architecture: from evidence to the ledger](../../docs/architecture.md#73-from-evidence-to-the-ledger)
- [Data model: ledger](../../docs/data-model.md#3-ledger-what-it-means) and [gains](../../docs/data-model.md#4-gains)
- [Low-level design](../../docs/lld/ledger.md): stages, matching, open records and runs
- [Investment gains](../../docs/proposals/investment-gains.md)
- [Decision 0006: a job with stages](../../docs/adr/0006-ledger-job.md),
  [0007: evidence and meaning apart](../../docs/adr/0007-evidence-and-meaning-apart.md) and
  [0008: gains by hand](../../docs/adr/0008-gains-by-hand.md)
- Infrastructure: [Lambda](../../infra/cfn/ledger-lambda.yml), [schedules](../../infra/cfn/eventbridge.yml)
