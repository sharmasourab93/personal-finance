#!/usr/bin/env bash
# Run the dev secret workflow operations from the repository root.
{ set +xv; } 2>/dev/null
set -euo pipefail

resolve_parameters() {
  parameter_default() {
    jq -er --arg key "$1" '.[] | select(.ParameterKey == $key) | .ParameterValue' "$PARAMETERS_FILE"
  }
  gmail_name="${GMAIL_CREDENTIALS_PARAMETER_NAME:-$(parameter_default GmailCredentialsParameterName)}"
  passwords_name="${STATEMENT_PASSWORDS_PARAMETER_NAME:-$(parameter_default StatementPasswordsParameterName)}"
  aurora_name=""
  if [[ -n "${BOOKKEEPER_PARAMETERS_FILE:-}" ]]; then
    aurora_name="$(jq -er '.[] | select(.ParameterKey == "AuroraConnectionParameterName") | .ParameterValue' \
      "$BOOKKEEPER_PARAMETERS_FILE")"
    if [[ "$aurora_name" != /personal-finance/dev/book-keeper/aurora-connection ||
          "$aurora_name" == "$gmail_name" || "$aurora_name" == "$passwords_name" ]]; then
      echo "::error::Check the dedicated BookKeeper Aurora connection parameter path."
      exit 1
    fi
  fi
  user="${SECRETS_DEPLOYER_USER_NAME:-$(parameter_default GitHubDeployerUserName)}"
  parameter_path_pattern='^(/[A-Za-z0-9_.-]+)+$'
  if [[ ! "$gmail_name" =~ $parameter_path_pattern || ! "$passwords_name" =~ $parameter_path_pattern || ! "$user" =~ ^[A-Za-z0-9_+=,.@-]{1,64}$ ]]; then
    echo "::error::Check the SSM parameter paths and dev GitHub AWS IAM username."
    exit 1
  fi
  if [[ "$gmail_name" == "$passwords_name" ]]; then
    echo "::error::Gmail OAuth credentials and statement passwords require different SSM paths."
    exit 1
  fi
  printf 'GMAIL_SSM_PARAMETER_NAME=%s\nSTATEMENT_PASSWORDS_SSM_PARAMETER_NAME=%s\nSECRETS_DEPLOYER_USER_NAME=%s\n' \
    "$gmail_name" "$passwords_name" "$user" >> "$GITHUB_ENV"
  printf 'AURORA_CONNECTION_SSM_PARAMETER_NAME=%s\n' "$aurora_name" >> "$GITHUB_ENV"
}

deploy_writer() {
  aws cloudformation validate-template --template-body "file://${TEMPLATE_FILE}"
  aws cloudformation deploy \
    --stack-name "$STACK_NAME" \
    --template-file "$TEMPLATE_FILE" \
    --capabilities CAPABILITY_NAMED_IAM \
    --parameter-overrides "GmailCredentialsParameterName=$GMAIL_SSM_PARAMETER_NAME" \
      "StatementPasswordsParameterName=$STATEMENT_PASSWORDS_SSM_PARAMETER_NAME" \
      "AuroraConnectionParameterName=${AURORA_CONNECTION_SSM_PARAMETER_NAME:-}" \
      "GitHubDeployerUserName=$SECRETS_DEPLOYER_USER_NAME" \
    --tags Project=personal-finance Environment=dev \
    --no-fail-on-empty-changeset
}

# Scope the restrictive umask and request-file cleanup to this operation.
publish_secure_string() (
  case "$SECRET_TARGET" in
    gmail-oauth)
      parameter_name="$GMAIL_SSM_PARAMETER_NAME"
      requirement='GMAIL_OAUTH_JSON must contain nonempty client_id, client_secret, and refresh_token strings.'
      ;;
    statement-passwords)
      parameter_name="$STATEMENT_PASSWORDS_SSM_PARAMETER_NAME"
      requirement='STATEMENT_PASSWORDS must map labels to [password, s3_prefix] pairs, named settings objects, or legacy password strings.'
      ;;
    aurora-connection)
      parameter_name="${AURORA_CONNECTION_SSM_PARAMETER_NAME:-}"
      if [[ "$parameter_name" != /personal-finance/dev/book-keeper/aurora-connection ||
            ! "${AWS_ACCOUNT_ID:-}" =~ ^[0-9]{12}$ ]]; then
        echo "::error::Configure the dev BookKeeper parameter path and AWS account first."
        exit 1
      fi
      requirement='AURORA_CONNECTION must contain only region, cluster_arn, database_name, and secret_arn for the dev Aurora cluster and its database login.'
      ;;
    *) echo "::error::Unknown secret target."; exit 1 ;;
  esac
  umask 077
  request="$(mktemp "$RUNNER_TEMP/email-reader-ssm-request.XXXXXX")"
  aws_error="$(mktemp "$RUNNER_TEMP/email-reader-ssm-error.XXXXXX")"
  trap 'rm -f -- "$request" "$aws_error"' EXIT

  overwrite=false
  if [[ "$OPERATION" == create-or-update ]]; then overwrite=true; fi
  if ! jq -n --arg name "$parameter_name" --arg target "$SECRET_TARGET" --argjson overwrite "$overwrite" '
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
    def valid_aurora_connection:
      env.AWS_REGION as $region
      | env.AWS_ACCOUNT_ID as $account
      | select(type == "object")
      | keys == ["cluster_arn", "database_name", "region", "secret_arn"]
        and .region == $region
        and .cluster_arn == "arn:aws:rds:\($region):\($account):cluster:personal-finance-dev-book-keeper"
        and (.database_name | type == "string" and test("^[a-z][a-z0-9_]{0,62}$"))
        and (.secret_arn | type == "string" and
             test("^arn:aws:secretsmanager:\($region):\($account):secret:[a-zA-Z0-9_+=.@!/-]+$"));
    (if $target == "gmail-oauth" then
        env.GMAIL_OAUTH_JSON | fromjson | select(type == "object")
        | {client_id, client_secret, refresh_token}
        | select(all(.[]; type == "string" and test("\\S"))) | tojson
      elif $target == "statement-passwords" then
        env.STATEMENT_PASSWORDS | fromjson | select(type == "object")
        | select(all(.[]; valid_statement_entry)) | tojson
      else
        env.AURORA_CONNECTION | select(fromjson | valid_aurora_connection)
      end) as $value
    | if ($value | utf8bytelength) <= 4096 then
        {Name: $name, Value: $value, Type: "SecureString", Tier: "Standard",
         DataType: "text", KeyId: "alias/aws/ssm", Overwrite: $overwrite}
      else error("Secret JSON exceeds the Standard parameter limit") end
  ' > "$request" 2>/dev/null || [[ ! -s "$request" ]]; then
    echo "::error::$requirement The stored JSON must fit within 4096 UTF-8 bytes."
    exit 1
  fi
  unset GMAIL_OAUTH_JSON STATEMENT_PASSWORDS AURORA_CONNECTION

  if ! aws ssm put-parameter --cli-input-json "file://$request" \
    --query '{Version:Version,Tier:Tier}' --output json 2> "$aws_error"; then
    if grep -q 'ParameterAlreadyExists' "$aws_error"; then
      echo "::error::The parameter already exists. Select create-or-update to replace its value."
    elif grep -Eqi 'AccessDenied|Unauthorized' "$aws_error"; then
      if grep -Eq 'kms:(Encrypt|GenerateDataKey|DescribeKey)' "$aws_error"; then
        echo "::error::KMS denied access while encrypting the SecureString. Check the SSM key permissions and any explicit denies."
      elif grep -Fqi 'explicit deny' "$aws_error"; then
        echo "::error::AWS reported an explicit deny for publishing this SecureString. Check the writer role's permissions boundary and applicable IAM and organization policies."
      else
        printf '::error::SSM denied publishing the %s target. Run configure-and-publish from the branch that adds the target to the writer policy.\n' "$SECRET_TARGET"
      fi
    else
      echo "::error::SSM PutParameter failed. Look up the call in AWS CloudTrail for details."
    fi
    exit 1
  fi
)

case "${1:-}" in
  resolve-parameters) resolve_parameters ;;
  deploy-writer) deploy_writer ;;
  publish) publish_secure_string ;;
  *) echo "::error::Expected resolve-parameters, deploy-writer, or publish."; exit 1 ;;
esac
