#!/usr/bin/env bash
# Choose the test areas for the unit test workflow. Run from the repository root.
# Each area is a folder under tests/.
set -euo pipefail

# Manual runs and merges to dev test everything.
files="pyproject.toml"
if [[ "$GITHUB_EVENT_NAME" == "pull_request" ]]; then
  # The checkout is a merge commit, and its first parent is the target branch.
  files="$(git -c core.quotePath=false diff --name-only --no-renames HEAD^1 HEAD)"
fi

all=(book_keeper email_reader ledger data_auto_deploy deployment monitoring nat_switch privacy)
areas=()
while IFS= read -r file; do
  case "$file" in
    # The alarms depend on names in the code and in the other templates.
    personal_finance/email_reader/lambda_handler.py)
      areas+=(email_reader monitoring) ;;
    personal_finance/book_keeper/lambda_handler.py | \
      personal_finance/book_keeper/database_writer/aurora_writer.py)
      areas+=(book_keeper monitoring) ;;
    personal_finance/ledger/lambda_handler.py | \
      personal_finance/ledger/runner.py)
      areas+=(ledger monitoring) ;;
    infra/cfn/monitoring.yml | infra/params/monitoring.json | \
      infra/cfn/book-keeper-lambda.yml | infra/cfn/email-reader-lambda.yml | \
      infra/cfn/sqs.yml | infra/params/lambda-bookkeeper-statement.json | \
      tests/monitoring/*)
      areas+=(email_reader monitoring) ;;
    personal_finance/book_keeper/* | tests/book_keeper/*)
      areas+=(book_keeper) ;;
    personal_finance/email_reader/* | tests/email_reader/*)
      areas+=(email_reader) ;;
    # The NAT switch also reads the network, the queues and the log groups.
    personal_finance/nat_switch/* | tests/nat_switch/* | \
      infra/cfn/nat-switch-lambda.yml | infra/cfn/network.yml | \
      infra/params/network.json)
      areas+=(nat_switch monitoring) ;;
    # The schedules start the Email Reader, the ledger and the NAT switch.
    .github/scripts/render-discovery-schedules.py | \
      .github/workflows/invoke-email-discovery.yml | \
      infra/cfn/eventbridge.yml | \
      infra/params/email-discovery-schedules.json)
      areas+=(email_reader ledger monitoring nat_switch) ;;
    personal_finance/data-auto-deploy/* | tests/data_auto_deploy/* | \
      .github/scripts/select-schema-files.py)
      areas+=(data_auto_deploy) ;;
    personal_finance/ledger/* | tests/ledger/* | \
      infra/cfn/ledger-lambda.yml)
      areas+=(ledger monitoring) ;;
    # These areas also build and check their package.
    .github/scripts/build-lambda.sh)
      areas+=(book_keeper email_reader ledger nat_switch deployment) ;;
    tests/deployment/* | .github/scripts/package-lambda.sh | \
      .github/workflows/deploy-lambda.yml | \
      .github/workflows/delete-cloudformation-stack.yml)
      areas+=(deployment) ;;
    tests/privacy/* | .githooks/* | .gitignore | \
      .github/scripts/check-sensitive-data.py | \
      .github/sensitive-data-allowlist.txt)
      areas+=(privacy) ;;
    # Shared files and new folders test everything.
    personal_finance/* | tests/* | pyproject.toml | \
      .github/scripts/check-lambda-package.py | \
      .github/scripts/select-test-areas.sh | \
      .github/workflows/personal-finance-unittests.yml)
      areas+=("${all[@]}") ;;
  esac
done <<< "$files"

selected="$(jq -cn '$ARGS.positional | unique' --args "${areas[@]}")"
echo "areas=$selected" >> "$GITHUB_OUTPUT"
# Coverage is only fair when every area ran.
if [[ "$(jq length <<< "$selected")" == "${#all[@]}" ]]; then
  echo "everything=true" >> "$GITHUB_OUTPUT"
fi
echo "Selected: $selected"
