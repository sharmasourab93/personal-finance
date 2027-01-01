# Security policy

This project processes real bank and credit card statements for one person. It
is maintained by one person, so reports are handled on a best-effort basis.

## Supported version

Only the latest commit on `dev` is supported. There are no maintained releases.

## Reporting a vulnerability

Report vulnerabilities privately through GitHub: open the repository's
**Security** tab and select **Report a vulnerability**. Do not open a public
issue or pull request.

Include the affected file or workflow, how to reproduce the problem, and its
impact. Use synthetic data only. Do not test against the maintainer's AWS
account, mailbox or deployed resources.

If you find a credential or personal financial data in this repository, report
its location, not its value.

## What is sensitive here

- Statement PDFs, email content and the transactions extracted from them
- Account and card references, balances and statement passwords
- Gmail OAuth credentials, AWS credentials and database logins
- AWS account IDs, resource IDs and endpoints

None of these belong in code, tests, fixtures, logs, issues or pull requests.

## Controls in place

These controls are defined in this repository.

| Area | Control | Source |
|---|---|---|
| Mailbox access | Gmail access uses the read-only OAuth scope. | [authentication.py](personal_finance/email_reader/gmail/authentication.py) |
| Secrets | Gmail credentials and statement passwords are published to SSM as `SecureString` values, by a role that can write only the configured paths. | [Secrets template](infra/cfn/email-reader-secrets.yml), [publish script](.github/scripts/deploy-email-reader-secrets.sh) |
| Lambda logs | Handled failures are reported with fixed reason codes instead of document content or AWS response text. BookKeeper also logs the file name of each statement, which can contain a client code or account number, so treat its logs as private. | [book_keeper.py](personal_finance/book_keeper/book_keeper.py), [errors.py](personal_finance/email_reader/core/errors.py) |
| Document storage | The S3 bucket blocks public access, encrypts objects at rest and denies requests without TLS. | [s3.yml](infra/cfn/s3.yml) |
| Queues | SQS queues are encrypted at rest. | [sqs.yml](infra/cfn/sqs.yml), [email-reader-lambda.yml](infra/cfn/email-reader-lambda.yml) |
| Database | Aurora is encrypted and not publicly accessible. The `bookkeeper_writer` role can add transactions but is not granted update or delete on them. On dev, BookKeeper and the ledger job still use the admin login instead. | [Aurora template](infra/cfn/book-keeper-aurora.yml), [migration 0005](personal_finance/data-auto-deploy/sql/source/0005_grant_bookkeeper_writer.sql) |
| Database access | Local access uses an SSM session through a tunnel instance that has no inbound rules. | [Tunnel template](infra/cfn/book-keeper-aurora-tunnel.yml) |
| Repository contents | A check on every pull request, and an optional commit hook, reject private file types and values that look like credentials, account numbers or personal identifiers. | [check-sensitive-data.py](.github/scripts/check-sensitive-data.py) |
| Schema changes | The migration runner rejects edited migrations and direct statements that delete rows, truncate tables, or drop tables or columns. It also requires a recorded review for updates, column type changes and procedural code. | [deploy.py](personal_finance/data-auto-deploy/deploy.py) |

## Known gaps

- **PDFs are stored unlocked.** The Email Reader removes statement passwords
  before upload. After that, protection depends on S3 encryption and IAM.
- **Deployments use long-lived AWS access keys** stored as GitHub secrets, not
  OIDC. Some workflows use the keys directly instead of assuming a role.
- **The sensitive data check has limits.** It matches patterns, so it cannot
  recognise names, balances or transaction text. On a pull request it checks the
  final files, not each commit.
- **Git history holds AWS identifiers.** Earlier commits contain an account ID,
  a database endpoint and resource IDs. They are not credentials.
- **Migration checks are not a sandbox.** They do not inspect procedural code
  or dynamic SQL. A review comment shows that someone checked the file, not that
  it is safe.
- **Outbound HTTPS is not restricted by destination** in the committed network
  parameters. Traffic still needs an egress route.
- **There are no security alarms.** The [alarms](docs/monitoring.md) show only failures. There
  is also no automated dependency scanning configured in this repository.
- **Most GitHub Actions are pinned to version tags**, not commit hashes.
