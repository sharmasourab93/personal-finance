#!/usr/bin/env bash
# Never trace assignments or command arguments containing AWS identifiers.
{ set +xv; } 2>/dev/null
set -euo pipefail

SERVICE="${1:-}"
ENV_NAME="${ENV_NAME:-}"
PARAMETER_FILE="${PARAMETER_FILE:-}"
REGION="${AWS_REGION:-ap-south-1}"
CONNECT_BUCKET="${CONNECT_BUCKET:-false}"
ENABLE_VPC_ENDPOINTS="${ENABLE_VPC_ENDPOINTS:-false}"
AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-}"

fail() {
  echo "::error::$*" >&2
  exit 1
}

# Only selected query results reach variables; AWS diagnostics never reach logs.
aws_query() (
  local status=0 error_file error_text reason
  error_file="$(mktemp 2>/dev/null)" || {
    printf '::error::Could not prepare protected AWS diagnostics.\n' >&2
    return 1
  }
  trap 'rm -f -- "$error_file" 2>/dev/null' EXIT
  aws "$@" 2>"$error_file" || status=$?
  if (( status != 0 )); then
    error_text="$(<"$error_file")"
    # Emit fixed categories only, never the AWS response or resource identifiers.
    case "$error_text" in
      *"(AccessDenied)"*|*"(AccessDeniedException)"*|*"(UnauthorizedOperation)"*)
        reason="Access denied. Check the deployment role's permission for this operation and any explicit denies." ;;
      *"(ValidationError)"*"does not exist"*)
        reason="Requested stack not found. Check the stack name, branch environment, account secret, and region." ;;
      *"(ExpiredToken)"*|*"(ExpiredTokenException)"*|*"(InvalidClientTokenId)"*)
        reason="AWS credentials are expired or invalid. Configure credentials again." ;;
      *) reason="AWS returned an unclassified error. Inspect AWS directly for resource details." ;;
    esac
    printf '::error::AWS %s %s failed (exit %s). %s\n' \
      "$1" "$2" "$status" "$reason" >&2
    return "$status"
  fi
)

aws_quiet() {
  aws_query "$@" >/dev/null
}

# Replace one override without changing or evaluating other parameter values.
set_parameter() {
  local key="$1" value="$2" parameter
  local -a remaining=()
  for parameter in "${PARAM_OVERRIDES[@]}"; do
    if [[ "$parameter" != "$key="* ]]; then
      remaining+=("$parameter")
    fi
  done
  PARAM_OVERRIDES=("${remaining[@]}" "$key=$value")
}

stack_output() {
  aws_query cloudformation describe-stacks --stack-name "$1" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue | [0]" --output text
}

# Validate inputs and select the stack before contacting AWS.
[[ "$AWS_ACCOUNT_ID" =~ ^[0-9]{12}$ ]] || fail "AWS_ACCOUNT_ID must be set to a valid 12-digit account ID."
[[ "$ENV_NAME" =~ ^(dev|int|prod)$ ]] || fail "Invalid deployment environment."
[[ "$REGION" == ap-south-1 ]] || fail "Messaging deployments must target ap-south-1."
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"
export AWS_PAGER="" AWS_CLI_AUTO_PROMPT=off
[[ "$CONNECT_BUCKET" =~ ^(true|false)$ && "$ENABLE_VPC_ENDPOINTS" =~ ^(true|false)$ ]] || fail "Invalid deployment switch."

# Assume the same deployment role without logging STS responses or role IDs.
if [[ "$SERVICE" == configure-credentials ]]; then
  [[ "${GITHUB_ACTIONS:-}" == true && -n "${GITHUB_ENV:-}" ]] || fail "Credential configuration requires GitHub Actions."
  [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]] || fail "A valid GitHub run ID is required."
  ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/personal-finance-${ENV_NAME}-deploy"
  printf '::add-mask::%s\n' "$AWS_ACCOUNT_ID" "$ROLE_ARN"
  CREDENTIALS="$(aws_query sts assume-role --role-arn "$ROLE_ARN" \
    --role-session-name "personal-finance-${GITHUB_RUN_ID}" --duration-seconds 3600 \
    --query 'Credentials.[AccessKeyId,SecretAccessKey,SessionToken]' --output text)"
  IFS=$'\t' read -r ACCESS_KEY SECRET_KEY SESSION_TOKEN EXTRA <<< "$CREDENTIALS"
  [[ -n "$ACCESS_KEY" && -n "$SECRET_KEY" && -n "$SESSION_TOKEN" && -z "$EXTRA" &&
     "$ACCESS_KEY" != None && "$SECRET_KEY" != None && "$SESSION_TOKEN" != None &&
     "$CREDENTIALS" != *$'\n'* && "$CREDENTIALS" != *$'\r'* ]] \
    || fail "AWS did not return valid temporary credentials."
  # Escape workflow-command data before registering generated credentials.
  for value in "$ACCESS_KEY" "$SECRET_KEY" "$SESSION_TOKEN"; do
    printf '::add-mask::%s\n' "${value//%/%25}"
  done
  {
    printf 'AWS_ACCESS_KEY_ID=%s\n' "$ACCESS_KEY"
    printf 'AWS_SECRET_ACCESS_KEY=%s\n' "$SECRET_KEY"
    printf 'AWS_SESSION_TOKEN=%s\n' "$SESSION_TOKEN"
    printf 'AWS_REGION=%s\nAWS_DEFAULT_REGION=%s\n' "$REGION" "$REGION"
  } >> "$GITHUB_ENV"
  echo "AWS deployment credentials configured."
  exit 0
fi

case "$SERVICE" in
  sns|sqs)
    [[ "$PARAMETER_FILE" =~ ^[a-z0-9][a-z0-9-]{0,49}\.json$ ]] || fail "Select a JSON filename, without a directory, using up to 50 lowercase letters, numbers, or hyphens."
    RESOURCE_NAME="${PARAMETER_FILE%.json}"
    PARAM_FILE="infra/params/${PARAMETER_FILE}"
    STACK_NAME="personal-finance-${ENV_NAME}-${SERVICE}-${RESOURCE_NAME}"
    TEMPLATE_FILE="infra/cfn/${SERVICE}.yml"
    ;;
  endpoints)
    PARAM_FILE=infra/params/messaging-endpoints.json
    STACK_NAME="personal-finance-${ENV_NAME}-messaging-endpoints"
    TEMPLATE_FILE=infra/cfn/messaging-endpoints.yml
    ;;
  *) fail "Expected sns, sqs, or endpoints."
esac
[[ -f "$PARAM_FILE" ]] || fail "Selected deployment parameter file does not exist."

CALLER_ARN="$(aws_query sts get-caller-identity --query Arn --output text)"
[[ "$CALLER_ARN" == "arn:aws:sts::${AWS_ACCOUNT_ID}:assumed-role/personal-finance-${ENV_NAME}-deploy/"* ]] || fail "The expected deployment role is not active."
echo "AWS deployment identity verified."

# Parameter values are passed as array entries, never evaluated as shell commands.
jq -e 'type == "array" and
  all(.[]; (.ParameterKey | type == "string") and (.ParameterValue | type == "string") and
    (.ParameterKey | test("^[A-Za-z][A-Za-z0-9]*$")) and
    (.ParameterValue | test("[\r\n]") | not)) and
  ([.[].ParameterKey] | length == (unique | length))' "$PARAM_FILE" >/dev/null 2>&1 \
  || fail "Invalid deployment parameter file."
PARAMETER_LINES="$(jq -r '
  .[]
  | select(.ParameterKey != "EnvironmentName" and
           .ParameterKey != "ResourceName" and
           .ParameterKey != "EnableVpcEndpoints")
  | "\(.ParameterKey)=\(.ParameterValue)"
' "$PARAM_FILE" 2>/dev/null)" || fail "Could not read deployment parameters."
PARAM_OVERRIDES=()
if [[ -n "$PARAMETER_LINES" ]]; then
  mapfile -t PARAM_OVERRIDES <<< "$PARAMETER_LINES"
fi
PARAM_OVERRIDES+=("EnvironmentName=${ENV_NAME}")
if [[ "$SERVICE" != endpoints ]]; then
  PARAM_OVERRIDES+=("ResourceName=${RESOURCE_NAME}")
fi

# Resolve dependencies for the selected service.
if [[ "$SERVICE" == sns && "$CONNECT_BUCKET" == true ]]; then
  BUCKET_STACK="personal-finance-${ENV_NAME}-attachments"
  echo "Resolving the attachment bucket from its existing CloudFormation stack."
  BUCKET_NAME="$(stack_output "$BUCKET_STACK" AttachmentBucketName)" || {
    status=$?
    printf '::error::Cannot connect bucket notifications. Verify the existing attachment stack in Mumbai and cloudformation:DescribeStacks permission on the deployment role. To create SNS first, leave connect_bucket_notifications unchecked.\n' >&2
    exit "$status"
  }
  [[ "$BUCKET_NAME" =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]] || fail "The attachment stack must expose AttachmentBucketName."
  set_parameter AttachmentBucketName "$BUCKET_NAME"
elif [[ "$SERVICE" == sqs ]]; then
  SOURCE_TOPIC="$(jq -r '[.[] | select(.ParameterKey == "SourceTopicName") | .ParameterValue][0] // ""' "$PARAM_FILE" 2>/dev/null)" \
    || fail "Could not read the source topic parameter."
  # Explicitly clear a removed subscription on updates rather than retaining its old parameter value.
  if [[ -z "$SOURCE_TOPIC" ]]; then
    set_parameter SourceTopicName ""
  else
    [[ "$SOURCE_TOPIC" =~ ^[a-z0-9][a-z0-9-]{0,49}$ ]] || fail "SourceTopicName must be the SNS filename without .json."
    TOPIC_ARN="arn:aws:sns:${REGION}:${AWS_ACCOUNT_ID}:personal-finance-${ENV_NAME}-${SOURCE_TOPIC}"
    ACTUAL_TOPIC="$(aws_query sns get-topic-attributes --topic-arn "$TOPIC_ARN" --query Attributes.TopicArn --output text)"
    [[ "$ACTUAL_TOPIC" == "$TOPIC_ARN" ]] || fail "Deploy the source SNS topic first."
  fi
elif [[ "$SERVICE" == endpoints ]]; then
  PARAM_OVERRIDES+=("EnableVpcEndpoints=${ENABLE_VPC_ENDPOINTS}")
  VPC_ID=""
  PRIVATE_SUBNETS=""
  WORKLOAD_GROUP=""
  if [[ "$ENABLE_VPC_ENDPOINTS" == true ]]; then
    NETWORK_STACK="personal-finance-${ENV_NAME}-network"
    VPC_ID="$(stack_output "$NETWORK_STACK" VpcId)"
    PRIVATE_SUBNETS="$(stack_output "$NETWORK_STACK" PrivateSubnetIds)"
    WORKLOAD_GROUP="$(stack_output "$NETWORK_STACK" WorkloadSecurityGroupId)"
    [[ "$VPC_ID" =~ ^vpc-[a-f0-9]+$ && "$PRIVATE_SUBNETS" =~ ^subnet-[a-f0-9]+(,subnet-[a-f0-9]+)*$ && "$WORKLOAD_GROUP" =~ ^sg-[a-f0-9]+$ ]] || fail "The network stack is missing VPC, private subnet, or workload security group outputs."
  fi
  set_parameter VpcId "$VPC_ID"
  set_parameter PrivateSubnetIds "$PRIVATE_SUBNETS"
  set_parameter WorkloadSecurityGroupId "$WORKLOAD_GROUP"
fi

# Validate templates before deploying; connect S3 only after SNS succeeds.
echo "Validating deployment templates."
aws_quiet cloudformation validate-template --template-body "file://${TEMPLATE_FILE}"
if [[ "$SERVICE" == sns && "$CONNECT_BUCKET" == true ]]; then
  aws_quiet cloudformation validate-template --template-body file://infra/cfn/s3.yml
fi
echo "Deploying ${SERVICE} stack."
aws_quiet cloudformation deploy --stack-name "$STACK_NAME" --template-file "$TEMPLATE_FILE" \
  --parameter-overrides "${PARAM_OVERRIDES[@]}" \
  --tags Project=personal-finance "Environment=${ENV_NAME}" --no-fail-on-empty-changeset

if [[ "$SERVICE" == sns && "$CONNECT_BUCKET" == true ]]; then
  TOPIC_ARN="$(stack_output "$STACK_NAME" TopicArn)"
  [[ "$TOPIC_ARN" == "arn:aws:sns:${REGION}:${AWS_ACCOUNT_ID}:personal-finance-${ENV_NAME}-${RESOURCE_NAME}" ]] || fail "Unexpected SNS topic ARN; refusing to update bucket notifications."
  echo "Updating bucket notifications."
  aws_quiet cloudformation deploy --stack-name "$BUCKET_STACK" --template-file infra/cfn/s3.yml \
    --parameter-overrides "AttachmentNotificationTopicArn=${TOPIC_ARN}" --no-fail-on-empty-changeset
fi

echo "Messaging deployment completed."
