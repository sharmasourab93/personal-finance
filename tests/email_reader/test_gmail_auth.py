"""Exercise Gmail credential sources and OAuth refresh through the Google SDK."""

import json
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call

import pytest
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2 import reauth
from googleapiclient import discovery
from httplib2 import Http, Response

from email_reader.core.errors import AuthenticationError
from email_reader.gmail import (
    GmailAuthenticator,
    GmailCredentials,
    GmailReader,
)
from email_reader.gmail.authentication import GMAIL_SCOPES, GOOGLE_TOKEN_URI


@pytest.fixture
def credential_values():
    return {
        "client_id": "PRIVATE-client-id",
        "client_secret": "PRIVATE-secret",
        "refresh_token": "PRIVATE-refresh",
    }


@pytest.mark.parametrize("client_type", [None, "installed", "web"])
def test_credentials_accept_supported_shapes_and_hide_values_in_repr(
    credential_values, client_type
):
    payload = dict(credential_values)
    if client_type:
        token = payload.pop("refresh_token")
        payload = {client_type: payload, "refresh_token": token}

    credentials = GmailCredentials.from_mapping(payload)

    assert credentials.to_mapping() == credential_values
    assert "PRIVATE-" not in repr(credentials)


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ([], "invalid_credentials_configuration"),
        ({"web": {}, "installed": {}}, "invalid_credentials_configuration"),
        ({"web": "malformed"}, "invalid_credentials_configuration"),
        (
            {"client_id": "id", "client_secret": "secret"},
            "missing_oauth_credentials_or_refresh_token",
        ),
        (
            {
                "client_id": " ",
                "client_secret": "secret",
                "refresh_token": "token",
            },
            "missing_oauth_credentials_or_refresh_token",
        ),
    ],
)
def test_incomplete_or_ambiguous_credential_mapping(payload, reason):
    with pytest.raises(AuthenticationError) as error:
        GmailCredentials.from_mapping(payload)
    assert error.value.code == reason


@pytest.mark.parametrize("source", ["json", "individual"])
def test_credentials_from_environment_use_only_the_selected_source(
    credential_values, source
):
    if source == "json":
        env = {"GMAIL_CREDENTIALS_JSON": json.dumps(credential_values)}
    else:
        env = {
            f"GMAIL_{key.upper()}": value
            for key, value in credential_values.items()
        }
    assert (
        GmailCredentials.from_environment(env).to_mapping()
        == credential_values
    )


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ([], "invalid_credentials_environment"),
        ({}, "credentials_not_configured"),
        (
            {"GMAIL_CREDENTIALS_REFERENCE": "synthetic"},
            "env_requires_external_resolution",
        ),
        (
            {"GMAIL_CREDENTIALS_JSON": "malformed"},
            "invalid_credentials_environment",
        ),
        (
            {"GMAIL_CREDENTIALS_JSON": "{}", "GMAIL_CLIENT_ID": "id"},
            "mixed_credentials_environment",
        ),
        (
            {"GMAIL_CLIENT_ID": "id", "GMAIL_CLIENT_SECRET": "secret"},
            "incomplete_credentials_environment",
        ),
    ],
)
def test_invalid_credential_environment_is_classified(env, reason):
    with pytest.raises(AuthenticationError) as error:
        GmailCredentials.from_environment(env)
    assert error.value.code == reason


def test_authenticator_is_lazy_caches_per_connection_and_retries_failed_creation(
    credential_values,
):
    credentials = GmailCredentials.from_mapping(credential_values)
    clients = [object(), object()]
    load = Mock(return_value=credentials)
    create = Mock(side_effect=[None, *clients])
    authenticator = GmailAuthenticator(load, client_factory=create)
    load.assert_not_called()
    create.assert_not_called()

    with pytest.raises(AuthenticationError) as bad:
        authenticator.get_client("first")
    assert bad.value.code == "gmail_client_initialization_failed"
    assert authenticator.get_client("first") is clients[0]
    assert authenticator.get_client("first") is clients[0]
    assert authenticator.get_client("second") is clients[1]
    assert load.call_args_list == [
        call("first"),
        call("first"),
        call("second"),
    ]
    assert create.call_args_list == [call(credentials)] * 3


def test_environment_factory_binds_credentials_to_the_configured_account(
    credential_values,
):
    env = {
        "GMAIL_CREDENTIALS_JSON": json.dumps(credential_values),
        "GMAIL_CONNECTION_ID": "selected",
    }
    create = Mock()
    authenticator = GmailAuthenticator.from_environment(
        env, client_factory=create
    )

    with pytest.raises(AuthenticationError) as error:
        authenticator.get_client("different")
    assert error.value.code == "invalid_connection"
    create.assert_not_called()
    assert authenticator.get_client("selected") is create.return_value
    assert create.call_args.args[0].to_mapping() == credential_values


@pytest.mark.parametrize(
    ("from_loader", "reason"),
    [
        (True, "credentials_loader_failed"),
        (False, "gmail_client_initialization_failed"),
    ],
)
def test_authenticator_sanitizes_injected_failures(
    credential_values, from_loader, reason
):
    raw_error = RuntimeError("PRIVATE-provider-detail")
    loader = Mock(
        return_value=GmailCredentials.from_mapping(credential_values)
    )
    factory = Mock()
    failing_step = loader if from_loader else factory
    failing_step.side_effect = raw_error
    authenticator = GmailAuthenticator(loader, client_factory=factory)

    with pytest.raises(AuthenticationError) as error:
        authenticator.get_client("account")

    assert error.value.code == reason
    assert "PRIVATE-" not in str(error.value)


@pytest.mark.parametrize(
    ("sdk_error", "reason"),
    [
        (
            RefreshError("PRIVATE-response", {"error": "invalid_grant"}),
            "oauth_invalid_grant",
        ),
        (
            RefreshError("PRIVATE-response", {"error": "invalid_client"}),
            "oauth_invalid_client",
        ),
        (
            RefreshError("PRIVATE-response", retryable=True),
            "oauth_service_unavailable",
        ),
        (
            RefreshError(
                "PRIVATE-response", {"error": "PRIVATE-unrecognized"}
            ),
            "oauth_refresh_failed",
        ),
        (TransportError("PRIVATE-response"), "oauth_transport_failed"),
        (RuntimeError("PRIVATE-response"), "oauth_refresh_failed"),
    ],
)
def test_initial_refresh_failure_is_classified_and_redacted(
    monkeypatch, caplog, credential_values, sdk_error, reason
):
    token_grant = Mock(side_effect=sdk_error)
    build = Mock()
    monkeypatch.setattr(reauth, "refresh_grant", token_grant)
    monkeypatch.setattr(discovery, "build", build)

    reader = GmailReader.from_credentials(credential_values)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(AuthenticationError) as failure:
            reader.get_client("default")

    assert failure.value.code == reason
    token_grant.assert_called_once()
    build.assert_not_called()
    assert f"Gmail token refresh failed [reason={reason}]" in caplog.text
    assert "PRIVATE-" not in repr(
        [record.__dict__ for record in caplog.records]
    )
    assert "PRIVATE-" not in str(failure.value)


def test_real_sdk_refreshes_on_401_and_replays_original_request(
    monkeypatch, caplog, credential_values
):
    # The SDK uses UTC without a tzinfo for credential expiry.
    expires_later = datetime.now(timezone.utc).replace(
        tzinfo=None
    ) + timedelta(hours=1)
    refresh = credential_values["refresh_token"]
    token_grant = Mock(
        side_effect=[
            ("PRIVATE-access-one", refresh, expires_later, {}, None),
            ("PRIVATE-access-two", refresh, expires_later, {}, None),
        ]
    )
    wire = Mock()
    wire.side_effect = [
        (
            Response({"status": "401"}),
            b'{"error": {"message": "PRIVATE-response"}}',
        ),
        (Response({"status": "200"}), b'{"labels": []}'),
    ]
    monkeypatch.setattr(reauth, "refresh_grant", token_grant)
    monkeypatch.setattr(Http, "request", wire)
    reader = GmailReader.from_credentials(credential_values)

    with caplog.at_level(logging.DEBUG):
        assert reader.get_labels("default") == []
        assert reader.get_client("default") is reader.get_client("default")

    assert token_grant.call_count == 2
    for grant in token_grant.call_args_list:
        assert grant.args[1:] == (
            GOOGLE_TOKEN_URI,
            refresh,
            credential_values["client_id"],
            credential_values["client_secret"],
        )
        assert grant.kwargs["scopes"] == GMAIL_SCOPES
    initial, replay = wire.call_args_list
    assert initial.args == replay.args
    assert (
        initial.kwargs["headers"]["authorization"]
        == "Bearer PRIVATE-access-one"
    )
    assert (
        replay.kwargs["headers"]["authorization"]
        == "Bearer PRIVATE-access-two"
    )
    assert caplog.messages.count("Gmail token refresh started") == 2
    assert caplog.messages.count("Gmail token refresh completed") == 2
    assert "PRIVATE-" not in repr(
        [record.__dict__ for record in caplog.records]
    )


def test_invalid_authentication_configuration_fails_before_client_creation():
    factory = Mock()
    with pytest.raises(AuthenticationError) as bad_loader:
        GmailAuthenticator(None, client_factory=factory)
    assert bad_loader.value.code == "invalid_authentication_configuration"
    factory.assert_not_called()

    authenticator = GmailAuthenticator(
        Mock(return_value="invalid"), client_factory=factory
    )
    with pytest.raises(AuthenticationError) as bad_credentials:
        authenticator.get_client("account")
    assert bad_credentials.value.code == "invalid_credentials_configuration"
    factory.assert_not_called()


def test_gmail_environment_reader_uses_bound_connection_and_sanitizes_build_failure(
    monkeypatch, caplog, credential_values
):
    env = {
        "GMAIL_CREDENTIALS_JSON": json.dumps(credential_values),
        "GMAIL_CONNECTION_ID": "selected",
    }
    token_grant = Mock(
        return_value=("ephemeral-token", "refresh-token", None, {}, None)
    )
    build = Mock(side_effect=RuntimeError("PRIVATE-sdk-initialization"))
    monkeypatch.setattr(reauth, "refresh_grant", token_grant)
    monkeypatch.setattr(discovery, "build", build)
    reader = GmailReader.from_environment(env)

    with pytest.raises(AuthenticationError) as wrong:
        reader.get_client("wrong")
    assert wrong.value.code == "invalid_connection"
    token_grant.assert_not_called()

    with pytest.raises(AuthenticationError) as failed:
        reader.get_client("selected")
    assert failed.value.code == "gmail_client_initialization_failed"
    token_grant.assert_called_once()
    build.assert_called_once()
    assert "gmail_client_initialization_failed" in caplog.text
    assert "PRIVATE-" not in repr(
        [record.__dict__ for record in caplog.records]
    )
