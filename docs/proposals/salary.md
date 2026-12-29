# Salary records

**Built and tested locally. Not deployed, and nothing is uploaded.** This page describes how
salary slips are loaded, so that pay, its splits and its deductions are kept with the other
records. See
[all proposals](README.md) and the [next sources](next-sources.md).

This repository is public. Never add an employer, a name, a date of employment, an amount, a
real file name or the folder that holds the files.

## Flow

The files are downloaded by hand and have no password, so the Email Reader is not involved.

1. A local command checks each file and uploads it under its own name.
2. S3 sends the same event as for other documents.
3. BookKeeper reads the file, checks it and writes the rows.

Files go to `pfin-sourab/salary/<financial year>/` and keep their own names. The folder for April 2025
to March 2026 is `FY202526`. The bucket is private, but a name can
point to an employer, and it is stored in `source.bookkeeper_tracker`. Do not share it. The month
comes from the content, never from the name, and it also decides the
folder. The command never replaces a stored file, and it
refuses two files of one year with the same name.

This folder is outside `statements/`, which keeps it apart. It needed three small changes:

| Where | Change |
|---|---|
| S3 bucket | Send events for PDFs under `pfin-sourab/salary/` |
| Attachment queue | Let messages for this folder through its filter |
| BookKeeper | Permission to read this folder |

## What a slip contains

The real files use several layouts. All of them print the month, the earnings, the deductions,
the total of each, net pay and the amounts for the year to date. Some also print what the
employer pays on top.

**Stored:**

- Each earning and deduction, with its printed label, amount and year to date
- Each employer contribution that is printed apart from the earnings. Some slips print it only for
  the year to date.
- The totals, net pay and unpaid days, in the statement metadata

**Never stored or logged:** names, employee number, tax and provident fund numbers, bank account,
date of joining, job title, grade, location, and the employer's name and address.

Records from different employers are told apart by a hash of the employee number. Views show a
neutral label, such as `Employer 1`. An employee number is short, so a determined person with
access to the database could work it out from the hash. Treat the hash as private too.

## Checks

The reader refuses a slip if one of the first three fails.

| Check | On failure |
|---|---|
| Earnings add up to the printed total | Refuse |
| Deductions add up to the printed total | Refuse |
| Total earnings minus total deductions equals net pay | Refuse |
| Amounts for the year to date add up to their total | Save, and mark the slip |

A year-to-date total can differ on a genuine slip, so it does not block the month. An unknown
layout is refused, and so is a scanned image, because it has no text to check.

## Storage

Migration `0020` adds `source.salary_source_tracker`. One row is one printed line:

| Column | Notes |
|---|---|
| `statement_uuid`, `source_row_locator` | Primary key, as in the other source tables |
| `month` | First day of the salary month |
| `kind` | `earning`, `deduction` or `employer` |
| `category` | See below. Empty if the label is not known. |
| `description` | The printed label |
| `amount`, `year_to_date` | Exact values. For `employer` rows, one of them can be empty. |
| `raw_cells` | The printed cells of this line only |

**Categories:** basic, house rent, allowance, reimbursement, bonus, provident fund, pension,
income tax, professional tax and welfare fund.

Common labels are mapped in the code. A label that is unusual could point to an employer, so it is
not added to the code. Its row is saved without a category and listed by a review query. The totals
still prove that nothing is missing.

The document key is a hash of the employee number and the month. A copy
sent again is a duplicate. A changed slip for the same month is held for a person to review.

## Views

- `v_salary_by_month`: gross pay, the main deductions and net pay.
- `v_salary_by_year`: the same totals for each financial year and employer.

Both add up the months. The printed totals for the year to date are not used, because a slip leaves
out a line that was not paid in its month.

## Avoid counting twice

- Net pay is the same money as the salary credit in the bank statement. The ledger links them.
- A pension deduction also appears as a contribution in the [NPS statements](nps.md). Provident fund
  deductions will appear in the EPF statements. Those statements are the record of the asset, and
  the slip is the check.
- An employer contribution can be printed both as an earning and as a deduction. It is part of gross
  pay, but it never reaches the bank.

## Release

The order matters, because an event for a file that BookKeeper cannot read ends in the failure queue.

1. Apply migration `0020`.
2. Deploy BookKeeper, which includes the reader and the permission.
3. Deploy the queue filter, then the S3 event.
4. List what would be uploaded. Run this from `personal_finance/`:

   ```shell
   python -m book_keeper.upload_salary FOLDER
   ```

5. Upload one month first, from a folder with only that slip. Then upload the rest:

   ```shell
   python -m book_keeper.upload_salary FOLDER --bucket NAME --apply
   ```

6. Run the [review queries](../../personal_finance/data-auto-deploy/review/salary_coverage.sql).

A corrected slip needs a new file name. BookKeeper holds it for a person to review.

## Decisions

- **The original stays in S3.** It holds the personal details that the database leaves out, and it
  allows a slip to be read again if the reader improves.
- **A month without a readable file needs a new copy.** Text recognition on an image could misread
  an amount.
