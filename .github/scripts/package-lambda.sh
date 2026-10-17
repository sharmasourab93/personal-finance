#!/usr/bin/env bash
# Run from the repository root with the environment supplied by the Lambda workflow.
{ set +xv; } 2>/dev/null
set -euo pipefail
umask 077
AWS_ERROR_FILE="$(mktemp "$RUNNER_TEMP/lambda-package-error.XXXXXX")"
trap 'rm -f -- "$AWS_ERROR_FILE"' EXIT
aws_safe() {
  local result
  if result="$(aws "$@" 2>"$AWS_ERROR_FILE")"; then printf '%s\n' "$result"; else
    echo "::error::AWS $1 $2 failed. Check deployment permissions and resource details in AWS." >&2
    return 1
  fi
}
FUNCTION_SUFFIX="$(jq -er '.[] | select(.ParameterKey == "FunctionNameSuffix") | .ParameterValue' "$PARAM_FILE" 2>/dev/null)"
PREFIX="personal-finance-${ENV_NAME}"
STACK_NAME="${PREFIX}-${FUNCTION_SUFFIX}-lambda"
PARAMETERS="$RUNNER_TEMP/book-keeper-lambda-parameters.json"
TEMPLATE="$RUNNER_TEMP/book-keeper-packaged.yml"
# Keep static entries intact; CloudFormation checks their declared constraints.
jq --arg environment "$ENV_NAME" '
  ((any(.[]; .ParameterKey == "UseStatementPasswords" and .ParameterValue == "true")
    | if . then (env.STATEMENT_PASSWORDS // "") else "" end)
    | if . == "" then "{}" else . end | fromjson
    | if type == "object" and all(.[]; type == "string") then tojson else error("Invalid password mapping") end) as $passwords
  | map(select(.ParameterKey != "EnvironmentName" and .ParameterKey != "StatementPasswords"))
    + [{ParameterKey: "EnvironmentName", ParameterValue: $environment},
       {ParameterKey: "StatementPasswords", ParameterValue: $passwords}]' "$PARAM_FILE" > "$PARAMETERS" 2>/dev/null || {
    echo "::error::Could not prepare Lambda parameters. Check the selected parameter file and the STATEMENT_PASSWORDS JSON mapping."
    exit 1
  }
# Only the CI artifact upload needs a bucket name; runtime wiring stays in book-keeper-lambda.yml.
BUCKET="$(aws_safe cloudformation describe-stacks --stack-name "${PREFIX}-attachments" \
  --query "Stacks[0].Outputs[?OutputKey=='AttachmentBucketName'].OutputValue | [0]" --output text)"
mask() {
  local value="$1"
  if [[ -n "$value" ]]; then
    value="${value//%/%25}"; value="${value//$'\r'/%0D}"; value="${value//$'\n'/%0A}"
    printf '::add-mask::%s\n' "$value"
  fi
}
for value in "$AWS_ACCOUNT_ID" "$BUCKET" "${PREFIX}-${FUNCTION_SUFFIX}" "${PREFIX}-${FUNCTION_SUFFIX}-lambda-role"; do mask "$value"; done
while IFS= read -r -d '' value; do mask "$value"; done < <(
  jq -j '.[] | select(.ParameterKey == "StatementPasswords")
    | (.ParameterValue, (.ParameterValue | fromjson | .[] | ., tojson)) | . + "\u0000"' "$PARAMETERS"
)
aws_safe cloudformation package --template-file infra/cfn/book-keeper-lambda.yml --s3-bucket "$BUCKET" \
  --s3-prefix lambda-artifacts/book-keeper --output-template-file "$TEMPLATE" >/dev/null
printf 'stack_name=%s\nparameters_file=%s\ntemplate_file=%s\n' "$STACK_NAME" "$PARAMETERS" "$TEMPLATE" >> "$GITHUB_OUTPUT"
echo "Lambda package uploaded and deployment template prepared."
