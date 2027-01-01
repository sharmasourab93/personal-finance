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

  if [[ -n "${AURORA_CONNECTION_SSM_PARAMETER_NAME:-}" && "${AWS_ACCOUNT_ID:-}" =~ ^[0-9]{12}$ ]]; then
    local policy parameter_arn
    parameter_arn="arn:aws:ssm:${AWS_REGION}:${AWS_ACCOUNT_ID}:parameter${AURORA_CONNECTION_SSM_PARAMETER_NAME}"
    if policy="$(aws iam get-role-policy --role-name personal-finance-dev-email-reader-secret-writer \
      --policy-name write-email-reader-secrets --query PolicyDocument --output json 2>/dev/null)"; then
      if jq -e --arg arn "$parameter_arn" '
        any(.Statement[]; .Effect == "Allow"
          and ([.Action] | flatten | index("ssm:PutParameter") != null)
          and ([.Resource] | flatten | index($arn) != null))
      ' <<< "$policy" >/dev/null; then
        echo "Verified the deployed writer policy grants ssm:PutParameter on the dev Aurora connection path."
      else
        echo "::warning::The inline IAM policy read after deployment lacks ssm:PutParameter on the dev Aurora connection path."
      fi
    else
      echo "::notice::Writer stack deployed. The deployment role could not read the inline IAM policy for verification."
    fi
  fi
}

STATEMENT_ENTRY_RULE='
def valid_statement_entry:
  # The S3 path is in the EmailLabels table. Older entries still have one.
  (if type == "array" and length == 2 then .[0]
   elif type == "object" and length > 0
     and all(keys_unsorted[]; . == "s3_prefix" or . == "password") then
     if has("password") then .password else "" end
   else . end)
  | type == "string";
'

# Name the mistake. Print positions only, never a label or a password.
check_statement_passwords() {
  local wrong
  if ! jq -e 'type == "object"' <<< "$STATEMENT_PASSWORDS" >/dev/null 2>&1; then
    echo "::error::STATEMENT_PASSWORDS is not a valid JSON object. Look for a missing comma, a comma after the last entry, or curly quotes."
    return 1
  fi
  wrong="$(jq -r "$STATEMENT_ENTRY_RULE"'
    [to_entries | to_entries[]
      | select(.value.value | valid_statement_entry | not) | .key + 1]
    | join(", ")' <<< "$STATEMENT_PASSWORDS")"
  if [[ -n "$wrong" ]]; then
    echo "::error::STATEMENT_PASSWORDS has a wrong format in entry $wrong, counted from the top. Write each one as \"label\": \"password\"."
    return 1
  fi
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
      requirement='STATEMENT_PASSWORDS must map each label to its PDF password, or to an empty string. Older entries with a path are still accepted.'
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
  if [[ "$SECRET_TARGET" == statement-passwords ]]; then
    check_statement_passwords || exit 1
  fi
  umask 077
  request="$(mktemp "$RUNNER_TEMP/email-reader-ssm-request.XXXXXX")"
  aws_error="$(mktemp "$RUNNER_TEMP/email-reader-ssm-error.XXXXXX")"
  trap 'rm -f -- "$request" "$aws_error"' EXIT

  overwrite=false
  if [[ "$OPERATION" == create-or-update ]]; then overwrite=true; fi
  if ! jq -n --arg name "$parameter_name" --arg target "$SECRET_TARGET" --argjson overwrite "$overwrite" "$STATEMENT_ENTRY_RULE"'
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

  kms_denial='kms:(Encrypt|GenerateDataKey|DescribeKey)|KMSAccessDenied|KMS key.*(denied|not authorized)|not authorized.*(use|access).*KMS key'
  for attempt in 1 2 3 4; do
    if aws ssm put-parameter --cli-input-json "file://$request" \
      --query '{Version:Version,Tier:Tier}' --output json 2> "$aws_error"; then
      return 0
    fi
    if [[ "${WRITER_CONFIGURED:-false}" != true || "$attempt" == 4 ]] ||
      ! grep -Eqi 'AccessDenied|Unauthorized' "$aws_error" ||
      grep -Eqi "$kms_denial|explicit deny" "$aws_error"; then
      break
    fi
    printf 'SSM denied access after the IAM update. Retrying in %s seconds.\n' "$((attempt * 5))"
    sleep "$((attempt * 5))"
  done

  if [[ "$(cat "$aws_error")" =~ An\ error\ occurred\ \(([[:alnum:]]+)\)\ when\ calling\ the\ PutParameter\ operation ]]; then
    printf '::notice::AWS returned %s for PutParameter at %s.\n' "${BASH_REMATCH[1]}" "$(date -u +%FT%TZ)"
  fi
  if grep -q 'ParameterAlreadyExists' "$aws_error"; then
    echo "::error::The parameter already exists. Select create-or-update to replace its value."
  elif grep -Eqi "$kms_denial" "$aws_error"; then
    echo "::error::KMS denied encryption for this SecureString. Check the SSM key permissions and applicable policies."
  elif grep -Fqi 'explicit deny' "$aws_error"; then
    echo "::error::AWS reported an explicit deny. Check the writer role's permissions boundary and any applicable IAM or organization policies."
  elif grep -Eqi 'no identity-based policy allows.*ssm:PutParameter' "$aws_error"; then
    echo "::error::AWS reported that the writer role lacks an identity policy allowing ssm:PutParameter on this path."
  elif grep -Eqi 'AccessDenied|Unauthorized' "$aws_error"; then
    printf '::error::AWS denied PutParameter for the %s target. Check the matching PutParameter event in CloudTrail for the authorization reason.\n' "$SECRET_TARGET"
  else
    echo "::error::SSM PutParameter failed. Check the matching CloudTrail event for details."
  fi
  exit 1
)

case "${1:-}" in
  resolve-parameters) resolve_parameters ;;
  deploy-writer) deploy_writer ;;
  publish) publish_secure_string ;;
  *) echo "::error::Expected resolve-parameters, deploy-writer, or publish."; exit 1 ;;
esac
