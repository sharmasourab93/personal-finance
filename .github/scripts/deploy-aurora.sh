#!/usr/bin/env bash
{ set +xv; } 2>/dev/null
set -euo pipefail

TEMPLATE_FILE=infra/cfn/book-keeper-aurora.yml
PARAM_FILE=infra/params/aurora-bookkeeper.json
REGION="${AWS_REGION:-ap-south-1}"
PREVIEW_ONLY="${PREVIEW_ONLY:-false}"
IAM_ACTION_PATTERN='authorized to perform: *([a-z][a-z0-9-]*:[A-Za-z]+)'

fail() {
  printf '::error::%s\n' "$*" >&2
  exit 1
}

aws_query() {
  local response exit_code
  if response="$(aws "$@" 2>&1)"; then
    printf '%s\n' "$response"
  else
    exit_code=$?
    printf '::error::AWS %s %s failed (exit %s).\n' "$1" "$2" "$exit_code" >&2
    if [[ "$response" =~ $IAM_ACTION_PATTERN ]]; then
      printf '::error::The deployment role was denied %s.\n' "${BASH_REMATCH[1]}" >&2
    elif [[ "$response" == *AccessDenied* || "$response" == *UnauthorizedOperation* ]]; then
      printf '::error::Check the deployment role permissions for this operation.\n' >&2
    elif [[ "$response" == *ROLLBACK_COMPLETE* ]]; then
      printf '::error::The failed stack is in ROLLBACK_COMPLETE. Review the stack before recreating it.\n' >&2
    fi
    return "$exit_code"
  fi
}

show_resource_failures() {
  local failures logical_id status reason
  failures="$(aws cloudformation describe-stack-events --stack-name "$STACK_NAME" --no-paginate \
    --query "StackEvents[?ResourceStatus=='CREATE_FAILED'||ResourceStatus=='UPDATE_FAILED']" \
    --output json 2>/dev/null)" || return 0
  while IFS=$'\t' read -r logical_id status reason; do
    [[ "$logical_id" =~ ^[A-Za-z0-9]+$ ]] || continue
    printf '::error::CloudFormation %s %s.\n' "$logical_id" "$status" >&2
    if [[ "$reason" =~ $IAM_ACTION_PATTERN ]]; then
      printf '::error::The deployment role was denied %s.\n' "${BASH_REMATCH[1]}" >&2
    fi
  done < <(jq -r --arg started "$1" '
    [.[] | select(.Timestamp >= $started)] | .[:6][]
    | [.LogicalResourceId, .ResourceStatus, .ResourceStatusReason] | @tsv
  ' <<< "$failures")
}

[[ "${ENV_NAME:-}" =~ ^(dev|int|prod)$ ]] || fail "Select a valid deployment environment."
[[ "${AWS_ACCOUNT_ID:-}" =~ ^[0-9]{12}$ ]] || fail "Set the deployment account secret."
[[ "$REGION" == ap-south-1 ]] || fail "The Aurora stack targets ap-south-1."
[[ "$PREVIEW_ONLY" =~ ^(true|false)$ ]] || fail "Invalid preview selection."
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION" AWS_PAGER="" AWS_CLI_AUTO_PROMPT=off
STACK_PREFIX="personal-finance-${ENV_NAME}"
STACK_NAME="${STACK_PREFIX}-book-keeper-aurora"

PARAMETER_LINES="$(jq -er '
  if type == "array" and
     all(.[]; (.ParameterKey | test("^[A-Za-z][A-Za-z0-9]*$")) and
         (.ParameterValue | type == "string") and
         (.ParameterValue | test("[\u0000\r\n]") | not)) and
     ([.[].ParameterKey] | length == (unique | length))
  then .[] | select(.ParameterKey != "EnvironmentName") | "\(.ParameterKey)=\(.ParameterValue)"
  else error("Invalid parameter file") end
' "$PARAM_FILE" 2>/dev/null)" || fail "Invalid Aurora parameter file."
mapfile -t PARAM_OVERRIDES <<< "$PARAMETER_LINES"
PARAM_OVERRIDES+=("EnvironmentName=$ENV_NAME")
ENGINE_VERSION=""
for override in "${PARAM_OVERRIDES[@]}"; do
  if [[ "$override" == EngineVersion=* ]]; then
    ENGINE_VERSION="${override#EngineVersion=}"
  fi
done
[[ -n "$ENGINE_VERSION" ]] || fail "Set EngineVersion in the Aurora parameter file."

CALLER_ARN="$(aws_query sts get-caller-identity --query Arn --output text)"
[[ "$CALLER_ARN" == "arn:aws:sts::${AWS_ACCOUNT_ID}:assumed-role/${STACK_PREFIX}-deploy/"* ]] \
  || fail "The expected deployment role is not active."
aws_query cloudformation validate-template --template-body "file://${TEMPLATE_FILE}" >/dev/null

NETWORK_OUTPUTS="$(aws_query cloudformation describe-stacks --stack-name "${STACK_PREFIX}-network" \
  --query 'Stacks[0].Outputs' --output json)"
jq -e --arg prefix "$STACK_PREFIX" '
  def output($name): first(.[] | select(.ExportName == ($prefix + $name)) | .OutputValue)? // "";
  (output("-vpc-id") | test("^vpc-[a-f0-9]+$")) and
  (output("-private-subnet-ids") | test("^subnet-[a-f0-9]+(,subnet-[a-f0-9]+)+$"))
' <<< "$NETWORK_OUTPUTS" >/dev/null || fail "Deploy the network stack with its VPC and private subnet exports first."

if ORDERABLE="$(aws rds describe-orderable-db-instance-options --engine aurora-postgresql \
  --engine-version "$ENGINE_VERSION" --db-instance-class db.serverless --vpc --no-paginate \
  --query 'length(OrderableDBInstanceOptions)' --output text 2>&1)"; then
  [[ "$ORDERABLE" =~ ^[1-9][0-9]*$ ]] \
    || fail "The configured Aurora PostgreSQL version is not orderable on db.serverless in Mumbai."
elif [[ "$ORDERABLE" == *"(AccessDenied)"* || "$ORDERABLE" == *"(AccessDeniedException)"* ||
        "$ORDERABLE" == *"(UnauthorizedOperation)"* ]]; then
  printf '::warning::The deployment role lacks rds:DescribeOrderableDBInstanceOptions. CloudFormation will check engine availability.\n'
else
  fail "Could not check engine availability with rds:DescribeOrderableDBInstanceOptions."
fi

DEPLOY_ARGS=(--stack-name "$STACK_NAME" --template-file "$TEMPLATE_FILE"
  --parameter-overrides "${PARAM_OVERRIDES[@]}" --tags Project=personal-finance "Environment=$ENV_NAME"
  --no-fail-on-empty-changeset)
if [[ "$PREVIEW_ONLY" == true ]]; then
  DEPLOY_ARGS+=(--no-execute-changeset)
fi
DEPLOY_STARTED="$(date -u +%Y-%m-%dT%H:%M:%S)"
if aws_query cloudformation deploy "${DEPLOY_ARGS[@]}" >/dev/null; then
  if [[ "$PREVIEW_ONLY" == true ]]; then
    echo "Preview complete. Review any generated change set in the CloudFormation console."
  else
    echo "Aurora CloudFormation deployment completed."
  fi
else
  exit_code=$?
  show_resource_failures "$DEPLOY_STARTED"
  exit "$exit_code"
fi
