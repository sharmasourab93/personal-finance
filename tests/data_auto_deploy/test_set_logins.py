"""Check the logins of the Lambdas without a database or AWS."""

import json
import sys
from base64 import b64decode
from hashlib import sha256
from hmac import digest
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "personal_finance/data-auto-deploy"


@pytest.fixture
def set_logins(monkeypatch):
    pytest.importorskip("pglast")
    monkeypatch.syspath_prepend(FOLDER)
    import set_logins

    yield set_logins
    for name in ("set_logins", "deploy"):
        sys.modules.pop(name, None)


def test_the_verifier_follows_the_example_of_rfc_7677(set_logins):
    salt = b64decode("W22ZaJ0SNY7soEsUEjb6gQ==")
    kind, parameters, keys = set_logins.verifier("pencil", salt).split("$")
    assert (kind, parameters) == (
        "SCRAM-SHA-256",
        "4096:W22ZaJ0SNY7soEsUEjb6gQ==",
    )
    stored, server = map(b64decode, keys.split(":"))
    nonce = "rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
    message = (
        "n=user,r=rOprNGfwEbeRWgbNEkqO,"
        f"r={nonce},s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096,c=biws,r={nonce}"
    ).encode()
    proof = b64decode("dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")
    signature = digest(stored, message, "sha256")
    client = bytes(a ^ b for a, b in zip(proof, signature, strict=True))
    assert sha256(client).digest() == stored
    assert digest(server, message, "sha256") == b64decode(
        "6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4="
    )


def login(set_logins, user="ledger_writer", opened=None):
    aurora = Mock(auth={"resourceArn": "cluster", "secretArn": "admin"})
    aurora.database = "example"
    aurora.begin.return_value = "transaction"
    aurora.client.execute_statement.side_effect = [
        {},
        {"records": [[{"stringValue": opened or user}]]},
    ]
    secrets = Mock()
    secrets.get_secret_value.return_value = {
        "SecretString": json.dumps({"username": user, "password": "Invented1"})
    }
    return aurora, lambda: set_logins.set_login(aurora, secrets, "own")


def test_the_password_is_never_sent_and_the_login_is_tried(set_logins):
    aurora, run = login(set_logins)
    assert run() == "ledger_writer"
    change, check = aurora.client.execute_statement.call_args_list
    assert change.kwargs["secretArn"] == "admin"
    assert change.kwargs["sql"].startswith(
        "ALTER ROLE ledger_writer LOGIN PASSWORD 'SCRAM-SHA-256$4096:"
    )
    assert "Invented1" not in str(aurora.mock_calls)
    aurora.client.commit_transaction.assert_called_once()
    assert check.kwargs["secretArn"] == "own"


def test_only_the_roles_of_the_lambdas_are_changed(set_logins):
    aurora, run = login(set_logins, user="bookkeeperadmin")
    with pytest.raises(ValueError):
        run()
    aurora.client.execute_statement.assert_not_called()


def test_a_login_that_opens_another_role_is_refused(set_logins):
    _, run = login(set_logins, opened="bookkeeperadmin")
    with pytest.raises(ValueError):
        run()
