"""Give the database roles of the Lambdas the passwords of their secrets.

    python set_logins.py <secret ARN>...

AURORA_CONNECTION names the cluster and the login that may change the roles, as
for deploy.py. It is safe to run again. Each new login is tried at the end.
"""

import json
import os
import sys
from base64 import b64encode
from hashlib import pbkdf2_hmac, sha256
from hmac import digest

import boto3
from deploy import Aurora

ROLES = ("bookkeeper_writer", "ledger_writer")
_ITERATIONS = 4096


def verifier(password: str, salt: bytes) -> str:
    """Return what PostgreSQL stores for a password (RFC 5803).

    The password itself is then never part of a statement or a log.
    """
    salted = pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    stored = sha256(digest(salted, b"Client Key", "sha256")).digest()
    server = digest(salted, b"Server Key", "sha256")
    salt_text, stored_text, server_text = (
        b64encode(value).decode() for value in (salt, stored, server)
    )
    return (
        f"SCRAM-SHA-256${_ITERATIONS}:{salt_text}${stored_text}:{server_text}"
    )


def set_login(aurora: Aurora, secrets, secret_arn: str) -> str:
    """Set the password of one role, then use the new login."""
    answer = secrets.get_secret_value(SecretId=secret_arn)
    login = json.loads(answer["SecretString"])
    role, password = login["username"], login["password"]
    if role not in ROLES or not password.isascii():
        raise ValueError("This secret is not a login of a Lambda")
    value = verifier(password, os.urandom(16))
    transaction = {**aurora.auth, "transactionId": aurora.begin()}
    # ALTER ROLE takes no parameters. The role is one of two fixed names, and
    # the verifier holds only base64 and the signs of its format.
    aurora.client.execute_statement(
        **transaction,
        database=aurora.database,
        sql=f"ALTER ROLE {role} LOGIN PASSWORD '{value}'",
    )
    aurora.client.commit_transaction(**transaction)

    answer = aurora.client.execute_statement(
        resourceArn=aurora.auth["resourceArn"],
        secretArn=secret_arn,
        database=aurora.database,
        sql="SELECT current_user::text",
    )
    if answer["records"] != [[{"stringValue": role}]]:
        raise ValueError("The new login opened another role")
    return role


def main(secret_arns: list[str]) -> None:
    aurora = Aurora()
    secrets = boto3.client(
        "secretsmanager", region_name=aurora.client.meta.region_name
    )
    for secret_arn in secret_arns:
        print(f"The login of {set_login(aurora, secrets, secret_arn)} works.")


if __name__ == "__main__":
    main(sys.argv[1:])
