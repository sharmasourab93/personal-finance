#!/usr/bin/env bash
# Run from the repository root with the environment supplied by the Lambda workflow.
{ set +xv; } 2>/dev/null
set -euo pipefail
umask 077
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
    for candidate in DescribeStacks HeadObject GetObject PutObject CreateMultipartUpload UploadPart CompleteMultipartUpload AbortMultipartUpload GetBucketLocation; do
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
      *AccessDenied*|*UnauthorizedOperation*|*Forbidden*|*"(403)"*)
        case "$operation" in
          PutObject|CreateMultipartUpload|UploadPart|CompleteMultipartUpload)
            reason="S3 artifact upload denied. Check the deployment role's s3:PutObject permission on lambda-artifacts/book-keeper/* and any explicit denies." ;;
          HeadObject|GetObject)
            reason="S3 artifact read/check denied. Check the deployment role's s3:GetObject permission on lambda-artifacts/book-keeper/* and any explicit denies." ;;
          DescribeStacks)
            reason="Attachment stack lookup denied. Check the deployment role's cloudformation:DescribeStacks permission." ;;
          *)
            reason="Access denied. Check deployment-role permissions, bucket policy and any explicit denies." ;;
        esac ;;
      *"(ValidationError)"*"does not exist"*)
        reason="The attachment stack was not found. Check the branch environment, deployment account and region." ;;
      *PermanentRedirect*|*AuthorizationHeaderMalformed*|*IllegalLocationConstraintException*)
        reason="S3 region mismatch. Check that the artifact bucket and deployment target use ap-south-1." ;;
      *"Unable to upload artifact"*"does not exist"*|*"refers to a file or folder that does not exist"*)
        reason="A local artifact referenced by the template is missing. Check the ZIP build and the template-relative Code path." ;;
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
FUNCTION_SUFFIX="$(jq -er '.[] | select(.ParameterKey == "FunctionNameSuffix") | .ParameterValue' "$PARAM_FILE" 2>/dev/null)"
PREFIX="personal-finance-${ENV_NAME}"
STACK_NAME="${PREFIX}-${FUNCTION_SUFFIX}-lambda"
PARAMETERS="$RUNNER_TEMP/book-keeper-lambda-parameters.json"
TEMPLATE="$RUNNER_TEMP/book-keeper-packaged.yml"
[[ -s infra/cfn/book-keeper-lambda.yml ]] || {
  echo "::error::The BookKeeper CloudFormation source template is missing or empty." >&2
  exit 1
}
[[ -s tmp/lambda-deployment/book-keeper-lambda.zip ]] || {
  echo "::error::The BookKeeper Lambda ZIP is missing or empty. Run the Linux ZIP build step before packaging." >&2
  exit 1
}
# Keep static entries intact; CloudFormation checks their declared constraints.
jq --arg environment "$ENV_NAME" '
  def valid_statement_entry:
    (if type == "array" and length == 2 then
       {password: .[0], s3_prefix: .[1]}
     else . end)
    | if type == "string" then true
    elif type == "object" then
      all(keys_unsorted[]; . == "s3_prefix" or . == "password")
      and (.s3_prefix | if type == "string" then test("\\S") else false end)
      and (if has("password") then
             (.password | if type == "string" then length > 0 else false end)
           else true end)
    else false end;
  def password_map:
    if type == "object" and all(.[]; valid_statement_entry) then
      with_entries(
        if (.value | type) == "string" then .
        elif (.value | type) == "array" then .value = .value[0]
        elif (.value | has("password")) then .value = .value.password
        else empty end
      )
    else error("Invalid statement settings") end;
  ((any(.[]; .ParameterKey == "UseStatementPasswords" and .ParameterValue == "true")
    | if . then (env.STATEMENT_PASSWORDS // "") else "" end)
    | if . == "" then "{}" else . end | fromjson
    | password_map | tojson) as $passwords
  | map(select(.ParameterKey != "EnvironmentName" and .ParameterKey != "StatementPasswords"))
    + [{ParameterKey: "EnvironmentName", ParameterValue: $environment},
       {ParameterKey: "StatementPasswords", ParameterValue: $passwords}]' "$PARAM_FILE" > "$PARAMETERS" 2>/dev/null || {
    echo "::error::Could not prepare Lambda parameters. Check the selected parameter file and the STATEMENT_PASSWORDS JSON mapping."
    exit 1
  }
# Only the CI artifact upload needs a bucket name; runtime wiring stays in book-keeper-lambda.yml.
BUCKET="$(aws_safe cloudformation describe-stacks --stack-name "${PREFIX}-attachments" \
  --query "Stacks[0].Outputs[?OutputKey=='AttachmentBucketName'].OutputValue | [0]" --output text)"
[[ -n "$BUCKET" && "$BUCKET" != None && "$BUCKET" != null ]] || {
  echo "::error::The attachment stack must expose a nonempty AttachmentBucketName output." >&2
  exit 1
}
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
