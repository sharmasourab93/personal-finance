"""Exercise the standalone Gmail commands without consent or network calls."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from email_reader.core.errors import AuthorizationError, EmailReaderError
from email_reader.gmail import GmailReader, authorize, local
from email_reader.gmail.authentication import GMAIL_SCOPES

_CLIENT = {
    "client_id": "synthetic-client",
    "client_secret": "synthetic-secret",
    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
    "token_uri": "https://oauth2.googleapis.com/token",
}
_REFRESH_TOKEN = "synthetic-refresh"
_LABEL = "Bank/Synthetic"


@pytest.fixture
def client_file(tmp_path):
    source = tmp_path / "desktop.json"
    source.write_text(json.dumps({"installed": _CLIENT}), encoding="utf-8")
    return source


@pytest.fixture
def consent():
    credentials = SimpleNamespace(
        refresh_token=_REFRESH_TOKEN,
        granted_scopes=GMAIL_SCOPES,
        to_json=Mock(
            return_value=json.dumps(
                _CLIENT | {"refresh_token": _REFRESH_TOKEN}
            )
        ),
    )
    flow = Mock()
    flow.run_local_server.return_value = credentials
    return SimpleNamespace(
        factory=Mock(return_value=flow), flow=flow, credentials=credentials
    )


def test_authorize_replaces_local_credentials_after_valid_consent(
    client_file, tmp_path, consent, capsys
):
    output = tmp_path / "nested" / "config.json"
    output.parent.mkdir()
    output.write_text("previous", encoding="utf-8")

    assert (
        authorize.authorize(
            client_file,
            output,
            timeout_seconds=17,
            flow_factory=consent.factory,
        )
        == output
    )

    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved == {
        "client_id": _CLIENT["client_id"],
        "client_secret": _CLIENT["client_secret"],
        "refresh_token": _REFRESH_TOKEN,
    }
    consent.credentials.to_json.assert_called_once_with(
        strip=["token", "expiry"]
    )
    assert (
        consent.flow.run_local_server.call_args.kwargs["timeout_seconds"] == 17
    )
    assert (
        consent.flow.run_local_server.call_args.kwargs["host"] == "127.0.0.1"
    )
    assert list(output.parent.iterdir()) == [output]
    assert _REFRESH_TOKEN not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("denied", "consent_incomplete_or_token_exchange_failed"),
        ("token", "refresh_token_not_returned"),
        ("scope", "gmail_access_not_granted"),
        ("payload", "missing_oauth_credentials_or_refresh_token"),
        ("fsync", "credentials_save_failed"),
        ("replace", "credentials_save_failed"),
    ],
)
def test_authorize_failure_preserves_existing_credentials_and_cleans_temp_files(
    client_file, tmp_path, consent, capsys, monkeypatch, failure, reason
):
    output = tmp_path / "config.json"
    output.write_text("previous", encoding="utf-8")
    private_error = "synthetic-private-provider-detail"
    if failure == "denied":
        consent.flow.run_local_server.side_effect = RuntimeError(private_error)
    elif failure == "token":
        consent.credentials.refresh_token = None
    elif failure == "scope":
        consent.credentials.granted_scopes = ()
    elif failure == "payload":
        consent.credentials.to_json.return_value = "{}"
    else:
        monkeypatch.setattr(
            authorize.os, failure, Mock(side_effect=OSError(private_error))
        )

    with pytest.raises(AuthorizationError) as error:
        authorize.authorize(client_file, output, flow_factory=consent.factory)

    assert error.value.code == reason
    assert output.read_text(encoding="utf-8") == "previous"
    assert not list(tmp_path.glob(".oauth-*.tmp"))
    assert private_error not in str(error.value) + capsys.readouterr().out


@pytest.mark.parametrize(
    ("client_json", "reason"),
    [
        ("not JSON", "client_file_unreadable"),
        ("{}", "desktop_oauth_client_required"),
    ],
)
def test_invalid_client_file_never_opens_consent(
    tmp_path, consent, client_json, reason
):
    source = tmp_path / "client.json"
    source.write_text(client_json, encoding="utf-8")

    with pytest.raises(AuthorizationError, match=reason):
        authorize.authorize(
            source, tmp_path / "output.json", flow_factory=consent.factory
        )

    consent.factory.assert_not_called()


@pytest.mark.parametrize("timeout", [0, -1, True, "10"])
def test_authorize_rejects_invalid_timeout_and_prevents_overwriting_client(
    client_file, consent, timeout
):
    with pytest.raises(AuthorizationError, match="invalid_timeout"):
        authorize.authorize(
            client_file, timeout_seconds=timeout, flow_factory=consent.factory
        )
    with pytest.raises(
        AuthorizationError, match="output_must_differ_from_client_file"
    ):
        authorize.authorize(
            client_file, client_file, flow_factory=consent.factory
        )
    consent.factory.assert_not_called()


def test_authorize_requires_exactly_one_default_client(
    tmp_path, consent, monkeypatch
):
    monkeypatch.setattr(authorize, "_REPOSITORY_DIRECTORY", tmp_path)
    output = tmp_path / "config.json"
    with pytest.raises(AuthorizationError, match="client_file_not_found"):
        authorize.authorize(output=output, flow_factory=consent.factory)
    for name in ("one", "two"):
        (
            tmp_path / f"client_secret_{name}.apps.googleusercontent.com.json"
        ).touch()
    with pytest.raises(AuthorizationError, match="multiple_client_files"):
        authorize.authorize(output=output, flow_factory=consent.factory)
    consent.factory.assert_not_called()


def test_desktop_flow_bounds_token_exchange_without_modifying_sdk_flow(
    monkeypatch,
):
    class Flow(SimpleNamespace):
        def fetch_token(self, **kwargs):
            return kwargs

    sdk_flow = Flow(
        oauth2session=object(),
        client_type="installed",
        client_config=_CLIENT,
        redirect_uri=None,
        code_verifier="synthetic-verifier",
        autogenerate_code_verifier=False,
    )
    factory = Mock(return_value=sdk_flow)
    monkeypatch.setattr(authorize, "create_local_flow", factory)

    bounded = authorize._flow_factory({"installed": _CLIENT})

    factory.assert_called_once_with({"installed": _CLIENT})
    assert bounded.oauth2session is sdk_flow.oauth2session
    assert bounded.fetch_token(code="fixture") == {
        "code": "fixture",
        "timeout": (10, 30),
    }
    assert bounded.fetch_token(timeout=(1, 2)) == {"timeout": (1, 2)}
    assert sdk_flow.fetch_token() == {}


@pytest.mark.parametrize(
    ("failure", "status", "reason"),
    [
        (AuthorizationError("invalid_timeout"), 1, "invalid_timeout"),
        (KeyboardInterrupt(), 130, "interrupted"),
    ],
)
def test_authorize_command_reports_sanitized_exit(
    monkeypatch, capsys, failure, status, reason
):
    monkeypatch.setattr(sys, "argv", ["authorize"])
    monkeypatch.setattr(authorize, "authorize", Mock(side_effect=failure))
    with pytest.raises(SystemExit) as error:
        authorize.main()
    assert error.value.code == status
    assert reason in capsys.readouterr().err


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"GMAIL_LABEL": " "}, "local_label_required"),
        ({"GMAIL_CONNECTION_ID": ""}, "inspection_invalid_request"),
        ({"GMAIL_USER_ID": " "}, "inspection_invalid_request"),
        ({"GMAIL_PAGE_TOKEN": "opaque"}, "local_page_token_unsupported"),
        ({"GMAIL_MESSAGE_ID": ""}, "inspection_invalid_request"),
        (
            {"GMAIL_MESSAGE_ID": "id", "GMAIL_QUERY": "is:unread"},
            "local_list_options_with_message",
        ),
        ({"GMAIL_UNREAD_ONLY": "yes"}, "local_invalid_boolean"),
        (
            {
                "GMAIL_ATTACHMENTS_ONLY": "true",
                "GMAIL_EXCLUDE_ATTACHMENTS": "TRUE",
            },
            "local_conflicting_attachment_filters",
        ),
        ({"GMAIL_MAX_RESULTS": "many"}, "inspection_invalid_request"),
        ({"GMAIL_MAX_RESULTS": "101"}, "inspection_invalid_request"),
        ({"GMAIL_QUERY": "x" * 4097}, "inspection_invalid_request"),
    ],
)
def test_local_rejects_invalid_settings_before_gmail_calls(changes, reason):
    reader = Mock(spec=GmailReader)

    with pytest.raises(EmailReaderError, match=reason):
        local.inspect_metadata(reader, {"GMAIL_LABEL": _LABEL} | changes)

    assert reader.mock_calls == []


def test_local_reads_one_message_or_the_filtered_list():
    reader = Mock(spec=GmailReader)
    connection = {"GMAIL_LABEL": _LABEL, "GMAIL_USER_ID": "synthetic-user"}
    assert (
        local.inspect_metadata(reader, connection | {"GMAIL_MESSAGE_ID": "id"})
        is reader.get_message.return_value
    )
    reader.get_message.assert_called_once_with(
        "local-gmail", "id", label=_LABEL, user_id="synthetic-user"
    )

    query = {
        "GMAIL_QUERY": "is:unread",
        "GMAIL_UNREAD_ONLY": "TrUe",
        "GMAIL_EXCLUDE_ATTACHMENTS": "TRUE",
        "GMAIL_MAX_RESULTS": "100",
    }
    assert (
        local.inspect_metadata(reader, connection | query)
        is reader.get_list.return_value
    )
    reader.get_list.assert_called_once_with(
        "local-gmail",
        _LABEL,
        user_id="synthetic-user",
        query="is:unread",
        max_results=100,
        unread_only=True,
        attachments_only=False,
        exclude_attachments=True,
    )


def test_local_command_prints_json_and_only_safe_error_hints(
    monkeypatch, capsys
):
    reader = Mock(spec=GmailReader)
    reader.get_list.return_value = [{"message_id": "synthetic"}]
    from_environment = Mock(return_value=reader)
    monkeypatch.setattr(GmailReader, "from_environment", from_environment)
    monkeypatch.setattr(
        local.os,
        "environ",
        {
            "GMAIL_LABEL": _LABEL,
            "GMAIL_CLIENT_ID": "test-client",
            "GMAIL_CREDENTIALS_JSON": "ignored",
        },
    )

    local.main()

    assert json.loads(capsys.readouterr().out) == [{"message_id": "synthetic"}]
    from_environment.assert_called_once_with(
        {"GMAIL_CLIENT_ID": "test-client"}, connection_id="local-gmail"
    )
    reader.get_list.side_effect = EmailReaderError("oauth_invalid_grant")
    with pytest.raises(SystemExit, match="Reconnect"):
        local.main()
