#!/usr/bin/env bash
# Upload the ZIPs of one Lambda and prepare its parameters: package-lambda.sh <name>.
# Run from the repository root with the environment supplied by the Lambda workflow.
{ set +xv; } 2>/dev/null
set -euo pipefail
umask 077
NAME="${1:?Name the Lambda to package.}"
# The settings of each Lambda. Artifact and connection parameters are added below.
case "$NAME" in
  book-keeper) SETTINGS="$(<infra/params/lambda-bookkeeper-statement.json)" ;;
  email-reader) SETTINGS='[{"ParameterKey": "ReservedConcurrentExecutions", "ParameterValue": "0"}]' ;;
  # Each ledger run stores the commit of its code.
  ledger) SETTINGS="[{\"ParameterKey\": \"CodeVersion\", \"ParameterValue\": \"$GITHUB_SHA\"}]" ;;
  *) echo "::error::Unknown Lambda: $NAME" >&2; exit 1 ;;
esac
AWS_ERROR_FILE="$(mktemp "$RUNNER_TEMP/lambda-package-error.XXXXXX")"
trap 'rm -f -- "$AWS_ERROR_FILE"' EXIT
aws_safe() {
  local result status error_text reason operation candidate
  if result="$(aws "$@" 2>"$AWS_ERROR_FILE")"; then printf '%s\n' "$result"; else
    status=$?
    # Packaging can report failures on either stream. Classify both without
    # printing the response, which can contain account IDs, ARNs and bucket keys.
    error_text="$result"$'\n'"$(<"$AWS_ERROR_FILE")"
    operation=""
    for candidate in DescribeStacks ValidateTemplate GetParameter HeadObject GetObject PutObject CreateMultipartUpload UploadPart CompleteMultipartUpload AbortMultipartUpload GetBucketLocation; do
      if [[ "$error_text" == *"when calling the $candidate operation"* ]]; then
        operation="$candidate"
        break
      fi
    done
    case "$error_text" in
      *ExpiredToken*|*InvalidClientTokenId*|*InvalidAccessKeyId*|*SignatureDoesNotMatch*|*"Unable to locate credentials"*)
        reason="AWS credentials are expired, missing or invalid. Check the configure-credentials step." ;;
      *NoSuchBucket*)
        reason="The artifact bucket does not exist. Check the attachment stack output and deployment account/region." ;;
      *ParameterNotFound*)
        reason="Publish the BookKeeper Aurora connection SecureString for this environment first." ;;
      *AccessDenied*|*UnauthorizedOperation*|*Forbidden*|*"(403)"*)
        case "$operation" in
          PutObject|CreateMultipartUpload|UploadPart|CompleteMultipartUpload)
            reason="S3 artifact upload denied. Check the deployment role's s3:PutObject permission on lambda-artifacts/$NAME/* and any explicit denies." ;;
          HeadObject|GetObject)
            reason="S3 artifact read/check denied. Check the deployment role's s3:GetObject permission on lambda-artifacts/$NAME/* and any explicit denies." ;;
          DescribeStacks)
              reason="Stack lookup denied. Check the deployment role's cloudformation:DescribeStacks permission." ;;
          ValidateTemplate)
            reason="Template validation denied. Check the deployment role's cloudformation:ValidateTemplate permission." ;;
          GetParameter)
            if [[ "$error_text" == *"no identity-based policy allows the ssm:GetParameter action"* ]]; then
              reason="The deployment role lacks an identity policy granting ssm:GetParameter on the BookKeeper Aurora connection path."
            else
              reason="SSM lookup denied. Check ssm:GetParameter on the BookKeeper Aurora connection path and access to its KMS key."
            fi ;;
          *)
            reason="Access denied. Check deployment-role permissions, bucket policy and any explicit denies." ;;
        esac ;;
      *"(ValidationError)"*"does not exist"*)
          reason="A required stack was not found. Check the branch environment, deployment account and region." ;;
      *PermanentRedirect*|*AuthorizationHeaderMalformed*|*IllegalLocationConstraintException*)
        reason="S3 region mismatch. Check that the artifact bucket and deployment target use ap-south-1." ;;
      *"Invalid template"*|*"Template format error"*|*"could not determine a constructor"*|*"while parsing"*|*"while scanning"*)
        reason="The AWS CLI could not parse the source template. Check its syntax and the CLI version." ;;
      *"Could not connect to the endpoint URL"*|*"SSL validation failed"*|*"Connect timeout"*|*"Read timeout"*)
        reason="AWS endpoint connection failed. Check runner connectivity, proxy settings and certificates." ;;
      *)
        reason="Unclassified packaging failure. Raw diagnostics are suppressed to protect AWS identifiers; inspect the failed operation in AWS." ;;
    esac
    if [[ -n "$operation" ]]; then reason="$operation: $reason"; fi
    printf '::error::AWS %s %s failed (exit %s). %s\n' "$1" "$2" "$status" "$reason" >&2
    return "$status"
  fi
}
PREFIX="personal-finance-${ENV_NAME}"
STACK_NAME="${PREFIX}-${NAME}-lambda"
PARAMETERS="$RUNNER_TEMP/$NAME-lambda-parameters.json"
TEMPLATE="infra/cfn/$NAME-lambda.yml"
CODE_ZIP="$RUNNER_TEMP/$NAME-lambda.zip"
DEPENDENCIES_ZIP="$RUNNER_TEMP/$NAME-dependencies.zip"
[[ -s "$TEMPLATE" ]] || {
  echo "::error::The $NAME CloudFormation source template is missing or empty." >&2
  exit 1
}
[[ -s "$CODE_ZIP" && -s "$DEPENDENCIES_ZIP" ]] || {
  echo "::error::The $NAME function or dependency layer ZIP is missing or empty." >&2
  exit 1
}
# The login of this Lambda, or nothing until the stack of the logins exists.
database_login() {
  local found
  if found="$(aws cloudformation describe-stacks --stack-name "${PREFIX}-database-logins" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" --output text 2>&1)"; then
    [[ "$found" == arn:aws:secretsmanager:* ]] && { printf '%s' "$found"; return; }
  elif [[ "$found" == *"does not exist"* ]]; then
    return
  fi
  echo "::error::The stack of the database logins could not be read." >&2
  return 1
}
LOGIN=""
case "$NAME" in
  book-keeper) LOGIN="$(database_login BookKeeperSecretArn)" ;;
  ledger)
    LOGIN="$(database_login LedgerSecretArn)"
    SETTINGS="$(jq -c --arg login "$LOGIN" \
      '. + [{ParameterKey: "DatabaseSecretArn", ParameterValue: $login}]' <<< "$SETTINGS")" ;;
esac
AURORA_PARAMETERS='[]'
if jq -e 'any(.[]; .ParameterKey == "UseAuroraConnection" and .ParameterValue == "true")' <<< "$SETTINGS" >/dev/null 2>&1; then
  AURORA_STACK="$(aws_safe cloudformation describe-stacks --stack-name "${PREFIX}-book-keeper-aurora" \
    --query 'Stacks[0].{StackStatus:StackStatus,Outputs:Outputs}' --output json)"
  AURORA_PARAMETER="$(aws_safe ssm get-parameter --name "/personal-finance/${ENV_NAME}/book-keeper/aurora-connection" \
    --with-decryption --query 'Parameter.{Type:Type,Value:Value}' --output json)"
  AURORA_PARAMETERS="$(
    jq -ce --argjson stack "$AURORA_STACK" --arg login "$LOGIN" --arg region "$AWS_REGION" --arg account "$AWS_ACCOUNT_ID" '
        select(.Type == "SecureString")
        | (.Value | fromjson) as $connection
        | select($connection | type == "object")
        | select($connection | keys == ["cluster_arn", "database_name", "region", "secret_arn"])
        | select($stack.StackStatus | IN("CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE", "IMPORT_COMPLETE"))
        | ($stack.Outputs | map({key: .OutputKey, value: .OutputValue}) | from_entries) as $outputs
        | select($connection.region == $region)
        | select($connection.cluster_arn | type == "string" and . == $outputs.ClusterArn)
        | select($connection.database_name | type == "string" and . == $outputs.DatabaseName)
        | select($connection.secret_arn | type == "string" and
                 test("^arn:aws:secretsmanager:\($region):\($account):secret:[a-zA-Z0-9_+=.@!/-]+$"))
        | [
            {ParameterKey: "AuroraClusterArn", ParameterValue: $connection.cluster_arn},
            {ParameterKey: "AuroraSecretArn", ParameterValue: (if $login == "" then $connection.secret_arn else $login end)}
          ]
      ' 2>/dev/null <<< "$AURORA_PARAMETER"
  )" || {
    echo "::error::The Aurora connection SecureString must contain region, cluster_arn, database_name, and secret_arn for this environment's Aurora stack and Secrets Manager login." >&2
    exit 1
  }
  unset AURORA_PARAMETER
fi

BUCKET="$(aws_safe cloudformation describe-stacks --stack-name "${PREFIX}-attachments" \
  --query "Stacks[0].Outputs[?OutputKey=='AttachmentBucketName'].OutputValue | [0]" --output text)"
[[ -n "$BUCKET" && "$BUCKET" != None && "$BUCKET" != null ]] || {
  echo "::error::The attachment stack must expose a nonempty AttachmentBucketName output." >&2
  exit 1
}
ARTIFACT_KEY="lambda-artifacts/$NAME/${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
CODE_KEY="$ARTIFACT_KEY.zip"
DEPENDENCIES_KEY="$ARTIFACT_KEY-dependencies.zip"

# Deployment-generated artifact and connection parameters take precedence over static settings.
jq --arg environment "$ENV_NAME" --argjson aurora "$AURORA_PARAMETERS" \
  --arg bucket "$BUCKET" --arg code "$CODE_KEY" --arg dependencies "$DEPENDENCIES_KEY" '
  map(select(.ParameterKey as $key |
             (["EnvironmentName", "AuroraClusterArn", "AuroraDatabaseName", "AuroraSecretArn",
               "CodeBucket", "CodeKey", "DependenciesKey"] | index($key) | not)))
  + [
      {ParameterKey: "EnvironmentName", ParameterValue: $environment},
      {ParameterKey: "CodeBucket", ParameterValue: $bucket},
      {ParameterKey: "CodeKey", ParameterValue: $code},
      {ParameterKey: "DependenciesKey", ParameterValue: $dependencies}
    ]
  + $aurora
' <<< "$SETTINGS" > "$PARAMETERS" 2>/dev/null || {
    echo "::error::Could not prepare Lambda parameters. Check the settings of $NAME." >&2
    exit 1
  }
mask() {
  local value="$1"
  if [[ -n "$value" ]]; then
    value="${value//%/%25}"; value="${value//$'\r'/%0D}"; value="${value//$'\n'/%0A}"
    printf '::add-mask::%s\n' "$value"
  fi
}
for value in "$AWS_ACCOUNT_ID" "$BUCKET" "${PREFIX}-${NAME}" "${PREFIX}-${NAME}-lambda-role"; do mask "$value"; done
while IFS= read -r value; do mask "$value"; done < <(
  jq -r '.[] | select(.ParameterKey == "AuroraClusterArn" or .ParameterKey == "AuroraSecretArn" or .ParameterKey == "DatabaseSecretArn") |
         .ParameterValue' "$PARAMETERS"
)
aws_safe cloudformation validate-template --template-body "file://$TEMPLATE" >/dev/null
aws_safe s3 cp "$CODE_ZIP" "s3://$BUCKET/$CODE_KEY" --only-show-errors >/dev/null
aws_safe s3 cp "$DEPENDENCIES_ZIP" "s3://$BUCKET/$DEPENDENCIES_KEY" --only-show-errors >/dev/null
printf 'stack_name=%s\nparameters_file=%s\n' "$STACK_NAME" "$PARAMETERS" >> "$GITHUB_OUTPUT"
echo "Lambda function and dependency layer ZIPs uploaded and deployment parameters prepared."
