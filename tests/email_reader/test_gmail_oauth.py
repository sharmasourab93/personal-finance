"""Exercise Gmail consent, callback binding, PKCE, and token validation."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from email_reader.core.errors import AuthenticationError
from email_reader.gmail import GmailOAuth
from email_reader.gmail.authentication import GMAIL_SCOPES, GOOGLE_TOKEN_URI
from email_reader.gmail.oauth import create_local_flow


@pytest.fixture
def client_config():
    return {
        "web": {
            "client_id": "PRIVATE-oauth-client",
            "client_secret": "PRIVATE-oauth-secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_uri": GOOGLE_TOKEN_URI,
            "redirect_uris": ["https://example.invalid/callback"],
        },
    }


@pytest.fixture
def consent(client_config):
    redirect = client_config["web"]["redirect_uris"][0]
    flow = Mock()
    flow.authorization_url.return_value = (
        "https://accounts.google.com/o/oauth2/v2/auth?state=PRIVATE-state",
        "PRIVATE-state",
    )
    flow.code_verifier = "v" * 43
    flow.credentials = SimpleNamespace(
        refresh_token="PRIVATE-oauth-refresh", granted_scopes=GMAIL_SCOPES
    )
    factory = Mock(return_value=flow)
    return (
        GmailOAuth(client_config, redirect, flow_factory=factory),
        factory,
        flow,
    )


def test_authorization_preserves_state_pkce_scope_and_the_callback(
    consent, client_config
):
    oauth, factory, flow = consent
    request = oauth.begin_authorization()
    callback = (
        f"{request.redirect_uri}?state={request.state}&code=PRIVATE-code"
    )
    result = oauth.complete_authorization(callback, request)

    assert "PRIVATE-" not in repr(request)
    assert "PRIVATE-" not in repr(result)
    assert result.to_mapping() == {
        "client_id": "PRIVATE-oauth-client",
        "client_secret": "PRIVATE-oauth-secret",
        "refresh_token": "PRIVATE-oauth-refresh",
    }
    options = dict(scopes=GMAIL_SCOPES, redirect_uri=request.redirect_uri)
    assert factory.call_args_list == [
        call(client_config, **options, autogenerate_code_verifier=True),
        call(
            client_config,
            **options,
            state=request.state,
            code_verifier=flow.code_verifier,
            autogenerate_code_verifier=False,
        ),
    ]
    flow.authorization_url.assert_called_once_with(
        access_type="offline", prompt="consent"
    )
    flow.fetch_token.assert_called_once_with(
        authorization_response=callback, timeout=30
    )


@pytest.mark.parametrize(
    ("suffix", "reason"),
    [
        ("?state=other&code=PRIVATE-code", "oauth_state_mismatch"),
        (
            "?state=PRIVATE-state&state=other&code=PRIVATE-code",
            "oauth_state_mismatch",
        ),
        ("?state=&code=PRIVATE-code", "oauth_state_mismatch"),
        ("?state=PRIVATE-state&error=access_denied", "oauth_consent_denied"),
        ("?state=PRIVATE-state", "oauth_authorization_code_missing"),
        ("?state=PRIVATE-state&code=", "oauth_authorization_code_missing"),
        (
            "?state=PRIVATE-state&code=a&code=b",
            "oauth_authorization_code_missing",
        ),
        ("?state=PRIVATE-state&code", "invalid_oauth_callback"),
        (
            "?state=PRIVATE-state&code=PRIVATE-code#fragment",
            "oauth_callback_redirect_mismatch",
        ),
        (
            "/wrong?state=PRIVATE-state&code=PRIVATE-code",
            "oauth_callback_redirect_mismatch",
        ),
    ],
)
def test_callback_rejects_invalid_input_before_the_token_exchange(
    consent, suffix, reason
):
    oauth, factory, flow = consent
    request = oauth.begin_authorization()
    with pytest.raises(AuthenticationError) as error:
        oauth.complete_authorization(request.redirect_uri + suffix, request)

    assert error.value.code == reason
    assert "PRIVATE-" not in str(error.value)
    assert factory.call_count == 1
    flow.fetch_token.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"client_id": "different"},
        {"redirect_uri": "https://other.invalid"},
        {"state": ""},
        {"code_verifier": ""},
    ],
)
def test_callback_rejects_session_bound_to_another_client_or_redirect(
    consent, changes
):
    oauth, factory, flow = consent
    request = oauth.begin_authorization()
    callback = request.redirect_uri + "?state=PRIVATE-state&code=PRIVATE-code"

    with pytest.raises(AuthenticationError) as error:
        oauth.complete_authorization(callback, replace(request, **changes))

    assert error.value.code == "invalid_oauth_session"
    assert factory.call_count == 1
    flow.fetch_token.assert_not_called()


@pytest.mark.parametrize(
    ("refresh_token", "scopes", "reason"),
    [
        ("", GMAIL_SCOPES, "refresh_token_not_returned"),
        ("PRIVATE-oauth-refresh", ["unrelated"], "gmail_access_not_granted"),
    ],
)
def test_token_exchange_requires_refresh_token_and_requested_gmail_scope(
    consent, refresh_token, scopes, reason
):
    oauth, _, flow = consent
    request = oauth.begin_authorization()
    flow.credentials = SimpleNamespace(
        refresh_token=refresh_token, granted_scopes=scopes
    )
    callback = request.redirect_uri + "?state=PRIVATE-state&code=PRIVATE-code"
    with pytest.raises(AuthenticationError) as error:
        oauth.complete_authorization(callback, request)
    assert error.value.code == reason
    flow.fetch_token.assert_called_once()


@pytest.mark.parametrize(
    "verifier",
    ["v" * 42, "v" * 129, "!" * 43, None],
)
def test_begin_rejects_invalid_pkce_verifier(consent, verifier):
    oauth, _, flow = consent
    flow.code_verifier = verifier
    with pytest.raises(AuthenticationError) as error:
        oauth.begin_authorization()
    assert error.value.code == "invalid_oauth_authorization_request"


@pytest.mark.parametrize(
    ("callback", "reason"),
    [
        ("http://example.invalid/callback", "invalid_oauth_redirect_uri"),
        ("https://user@site.invalid/callback", "invalid_oauth_redirect_uri"),
        (
            "https://site.invalid/callback?other=1",
            "invalid_oauth_redirect_uri",
        ),
        (
            "https://site.invalid:invalid/callback",
            "invalid_oauth_redirect_uri",
        ),
        ("https://site.invalid/callback", "oauth_redirect_uri_not_registered"),
    ],
)
def test_web_callback_requires_a_valid_exact_registration(
    client_config, callback, reason
):
    with pytest.raises(AuthenticationError) as error:
        GmailOAuth(client_config, callback, flow_factory=Mock())
    assert error.value.code == reason


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("auth_uri", "https://example.invalid/o/oauth2/v2/auth"),
        (
            "auth_uri",
            "https://accounts.google.com/o/oauth2/v2/auth?redirect=evil",
        ),
        ("token_uri", "https://example.invalid/token"),
    ],
)
def test_client_configuration_restricts_google_oauth_endpoints(
    client_config, field, value
):
    client_config["web"][field] = value
    with pytest.raises(AuthenticationError) as error:
        GmailOAuth(
            client_config,
            "https://example.invalid/callback",
            flow_factory=Mock(),
        )
    assert error.value.code == "invalid_google_oauth_endpoints"


def test_desktop_loopback_exchanges_sdk_callback_as_https_only(
    client_config, consent
):
    _, factory, flow = consent
    loopback = "http://127.0.0.1:8050/callback"
    oauth = GmailOAuth(
        {"installed": client_config["web"]}, loopback, flow_factory=factory
    )
    request = oauth.begin_authorization()
    oauth.complete_authorization(
        loopback + "?state=PRIVATE-state&code=PRIVATE-code", request
    )
    assert factory.call_args.kwargs["redirect_uri"] == loopback
    flow.fetch_token.assert_called_once_with(
        authorization_response=(
            "https://127.0.0.1:8050/callback?state=PRIVATE-state&code=PRIVATE-code"
        ),
        timeout=30,
    )


def test_local_flow_rejects_web_client_without_starting_consent(client_config):
    with pytest.raises(AuthenticationError) as error:
        create_local_flow(client_config)
    assert error.value.code == "desktop_oauth_client_required"


@pytest.mark.parametrize(
    ("environment", "reason"),
    [
        ({}, "oauth_client_not_configured"),
        (
            {"GMAIL_CREDENTIALS_REFERENCE": "reference"},
            "env_requires_external_resolution",
        ),
        (
            {"GMAIL_OAUTH_CLIENT_JSON": "{}", "GMAIL_CLIENT_ID": "mixed"},
            "mixed_oauth_client_environment",
        ),
        (
            {"GMAIL_CLIENT_ID": "synthetic"},
            "oauth_redirect_uri_not_configured",
        ),
        (
            {
                "GMAIL_CLIENT_ID": "synthetic",
                "GMAIL_REDIRECT_URI": "https://example.invalid",
            },
            "incomplete_oauth_client_environment",
        ),
        (
            {
                "GMAIL_OAUTH_CLIENT_JSON": "broken",
                "GMAIL_REDIRECT_URI": "https://example.invalid",
            },
            "invalid_oauth_client_environment",
        ),
    ],
)
def test_oauth_environment_rejects_ambiguous_or_incomplete_sources(
    environment, reason
):
    with pytest.raises(AuthenticationError) as error:
        GmailOAuth.from_environment(environment, flow_factory=Mock())
    assert error.value.code == reason


@pytest.mark.parametrize("source", ["individual", "json"])
def test_oauth_environment_accepts_supported_sources_and_explicit_callback(
    consent, client_config, source
):
    _, factory, _ = consent
    if source == "json":
        env = {"GMAIL_OAUTH_CLIENT_JSON": json.dumps(client_config)}
    else:
        env = {
            "GMAIL_CLIENT_ID": "PRIVATE-oauth-client",
            "GMAIL_CLIENT_SECRET": "PRIVATE-oauth-secret",
        }
    env["GMAIL_REDIRECT_URI"] = "https://other.invalid/callback"
    oauth = GmailOAuth.from_environment(
        env,
        redirect_uri="https://example.invalid/callback",
        flow_factory=factory,
    )

    request = oauth.begin_authorization()

    assert request.redirect_uri == "https://example.invalid/callback"
    assert factory.call_args.args[0] == client_config
    assert factory.call_args.kwargs["scopes"] == GMAIL_SCOPES


@pytest.mark.parametrize(
    ("phase", "reason"),
    [
        ("factory", "oauth_flow_initialization_failed"),
        ("consent", "oauth_authorization_start_failed"),
        ("exchange", "oauth_token_exchange_failed"),
    ],
)
def test_oauth_provider_errors_are_sanitized(consent, caplog, phase, reason):
    oauth, factory, flow = consent
    raw_error = RuntimeError("PRIVATE-provider-response")
    if phase == "factory":
        factory.side_effect = raw_error
    if phase == "consent":
        flow.authorization_url.side_effect = raw_error
    if phase == "exchange":
        request = oauth.begin_authorization()
        flow.fetch_token.side_effect = raw_error
        callback = (
            request.redirect_uri + "?state=PRIVATE-state&code=PRIVATE-code"
        )

    with pytest.raises(AuthenticationError) as error:
        if phase == "exchange":
            oauth.complete_authorization(callback, request)
        else:
            oauth.begin_authorization()

    assert error.value.code == reason
    assert "PRIVATE-" not in str(error.value)
    assert "PRIVATE-" not in caplog.text


def test_desktop_flow_accepts_installed_client_config_without_opening_browser(
    client_config,
):
    flow = create_local_flow({"installed": client_config["web"]})
    assert flow.client_config["client_id"] == "PRIVATE-oauth-client"
    assert tuple(flow.oauth2session.scope) == GMAIL_SCOPES
    assert flow.autogenerate_code_verifier is True


def test_desktop_consent_refuses_non_loopback_https_redirect(client_config):
    with pytest.raises(AuthenticationError) as error:
        GmailOAuth(
            {"installed": client_config["web"]},
            "https://example.invalid/callback",
        )
    assert error.value.code == "desktop_oauth_loopback_required"
