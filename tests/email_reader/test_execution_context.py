"""Check environment and dependency wiring at the runtime composition boundary."""

import json
from unittest.mock import Mock, call

import boto3
import pytest

from aws_mocks import aws_client
from email_reader import execution_context
from email_reader.core.errors import AuthenticationError, EmailReaderError
from email_reader.dynamodb import EmailReaderDynamoDBApi
from email_reader.execution_context import (
    build_email_discovery,
    build_email_extraction,
)
from email_reader.gmail import GmailAuthenticator

_SETTINGS = {
    "DYNAMODB_LABELS_TABLE_NAME": "labels",
    "DYNAMODB_EMAIL_TRANSACTIONS_TABLE_NAME": "transactions",
    "GMAIL_CONNECTION_ID": "connection",
    "EMAIL_EXTRACTION_BUCKET": "output-bucket",
}
_CREDENTIALS = {
    "client_id": "synthetic-id",
    "client_secret": "synthetic-secret",
    "refresh_token": "synthetic-token",
}


@pytest.fixture
def dynamodb():
    return Mock(spec=EmailReaderDynamoDBApi)


@pytest.fixture
def mock_gmail(monkeypatch):
    create_client = Mock()
    monkeypatch.setattr(
        GmailAuthenticator, "_create_client", staticmethod(create_client)
    )
    return create_client


def test_discovery_without_labels_needs_no_aws_or_gmail_client(
    dynamodb, mock_gmail
):
    dynamodb.get_items.return_value = []
    session = Mock(spec=boto3.Session)
    discovery = build_email_discovery(
        dynamodb=dynamodb, aws_session=session, environment=_SETTINGS
    )

    assert discovery.run(
        {"event_type": "EMAIL_DISCOVERY", "has_attachment": False}
    ) == {
        "status": "COMPLETED",
        "connection_id": "connection",
        "labels": [],
    }
    dynamodb.get_items.assert_called_once_with("labels")
    session.client.assert_not_called()
    mock_gmail.assert_not_called()


@pytest.mark.parametrize(
    "credential_source", ["environment", "injected-ssm", "default-session-ssm"]
)
def test_discovery_credentials_are_loaded_lazily_and_reused_per_connection(
    dynamodb, mock_gmail, monkeypatch, credential_source
):
    use_ssm = credential_source != "environment"
    settings = {
        "DYNAMODB_LABELS_TABLE_NAME": "labels",
        "DYNAMODB_TABLE_NAME": "legacy-table",
    }
    session = Mock(spec=boto3.Session)
    ssm = session.client.return_value = aws_client("ssm")
    if use_ssm:
        settings["GMAIL_CREDENTIALS_REFERENCE"] = "/test/oauth"
        ssm.get_parameter.return_value = {
            "Parameter": {"Value": json.dumps(_CREDENTIALS)}
        }
    else:
        settings["GMAIL_CREDENTIALS_JSON"] = json.dumps(_CREDENTIALS)
    dynamodb.get_items.return_value = [
        {
            "connection_id": "default",
            "label_id": "watched",
            "Label_Name": "Bank/HDFC/CCExpense",
            "is_pdf": True,
            "is_email_notif": False,
        },
        {
            "connection_id": "default",
            "label_id": "another",
            "Label_Name": "Bank/SBI",
            "is_pdf": True,
            "is_email_notif": False,
        },
    ]
    messages = mock_gmail.return_value.users.return_value.messages.return_value
    messages.list.return_value.execute.return_value = {
        "messages": [{"id": "item"}]
    }
    messages.get.return_value.execute.return_value = {
        "id": "item",
        "internalDate": "1700000000123",
        "labelIds": ["watched", "another"],
        "threadId": "thread",
        "historyId": "cursor",
        "payload": {"mimeType": "application/pdf", "filename": "a.pdf"},
    }
    dynamodb.get_email.return_value = None
    dynamodb.insert_email.return_value = True
    monkeypatch.setattr("email_reader.email_discovery.sleep", Mock())

    session_factory = Mock(return_value=session)
    monkeypatch.setattr(boto3, "Session", session_factory)
    is_default_session = credential_source == "default-session-ssm"
    discovery = build_email_discovery(
        dynamodb=dynamodb,
        environment=settings,
        aws_session=None if is_default_session else session,
    )
    session_factory.assert_not_called()
    session.client.assert_not_called()
    mock_gmail.assert_not_called()

    response = discovery.run(
        {"event_type": "EMAIL_DISCOVERY", "has_attachment": True}
    )

    assert [outcome["registered"] for outcome in response["labels"]] == [1, 1]
    assert [
        request.args[0] for request in dynamodb.insert_email.call_args_list
    ] == ["legacy-table", "legacy-table"]
    mock_gmail.assert_called_once()
    assert session_factory.call_count == int(is_default_session)
    assert mock_gmail.call_args.args[0].to_mapping() == _CREDENTIALS
    if use_ssm:
        session.client.assert_called_once_with("ssm")
        ssm.get_parameter.assert_called_once_with(
            Name="/test/oauth", WithDecryption=True
        )
    else:
        session.client.assert_not_called()


def test_discovery_can_inherit_process_environment(dynamodb, monkeypatch):
    for name, value in _SETTINGS.items():
        monkeypatch.setenv(name, value)
    dynamodb.get_items.return_value = []

    result = build_email_discovery(dynamodb=dynamodb).run(
        {"has_attachment": False}
    )

    assert result["connection_id"] == "connection"
    dynamodb.get_items.assert_called_once_with("labels")


def test_extraction_uses_one_ssm_client_and_skips_password_secret_for_no_pdf(
    dynamodb, mock_gmail
):
    settings = {
        **_SETTINGS,
        "GMAIL_CREDENTIALS_REFERENCE": "/test/oauth",
        "STATEMENT_PASSWORDS_REFERENCE": "/test/statements",
    }
    session = Mock(spec=boto3.Session)
    ssm, s3 = aws_client("ssm"), aws_client("s3")
    clients = {"ssm": ssm, "s3": s3}
    session.client.side_effect = clients.__getitem__
    ssm.get_parameter.return_value = {
        "Parameter": {"Value": json.dumps(_CREDENTIALS)}
    }
    dynamodb.get_email.return_value = {
        "provider": "gmail",
        "selected_label": "label",
    }
    messages = mock_gmail.return_value.users.return_value.messages.return_value
    messages.get.return_value.execute.return_value = {
        "id": "message",
        "payload": {"mimeType": "image/png", "filename": "attachment.png"},
    }
    extraction = build_email_extraction(
        dynamodb=dynamodb, environment=settings, aws_session=session
    )
    ssm.get_parameter.assert_not_called()
    mock_gmail.assert_not_called()

    extraction.run("connection", "message")

    assert session.client.call_args_list == [call("ssm"), call("s3")]
    ssm.get_parameter.assert_called_once_with(
        Name="/test/oauth", WithDecryption=True
    )
    dynamodb.get_email.assert_called_once_with(
        "transactions", connection_id="connection", message_id="message"
    )
    dynamodb.update_fields.assert_called_once_with(
        "transactions",
        {"connection_id": "connection", "message_id": "message"},
        {
            "extraction_status": "NO_PDF",
            "extraction_objects": [],
            "extraction_error": None,
            "has_attachment": True,
        },
        conditions={"extraction_status": None},
    )
    s3.put_object.assert_not_called()


@pytest.mark.parametrize(
    "missing",
    ["DYNAMODB_EMAIL_TRANSACTIONS_TABLE_NAME", "EMAIL_EXTRACTION_BUCKET"],
)
def test_extraction_rejects_missing_required_configuration(dynamodb, missing):
    settings = {
        name: value for name, value in _SETTINGS.items() if name != missing
    }

    with pytest.raises(EmailReaderError) as failure:
        build_email_extraction(
            dynamodb=dynamodb, environment=settings, aws_session=Mock()
        )

    assert failure.value.code == "invalid_extraction_configuration"
    assert dynamodb.mock_calls == []


@pytest.mark.parametrize("unavailable_service", ["s3", "ssm"])
def test_extraction_client_initialization_failure_is_sanitized(
    dynamodb, caplog, unavailable_service
):
    original = RuntimeError("private-service-endpoint")
    session = Mock(spec=boto3.Session)

    def connect(service):
        if service == unavailable_service:
            raise original
        return aws_client(service)

    session.client.side_effect = connect
    with pytest.raises(RuntimeError) as failure:
        build_email_extraction(
            dynamodb=dynamodb, environment=_SETTINGS, aws_session=session
        )

    assert failure.value is original
    assert (
        f"{unavailable_service.upper()} client initialization failed"
        in caplog.text
    )
    assert "private-" not in caplog.text


def test_discovery_bound_reader_rejects_other_connections_before_secret_lookup(
    dynamodb, mock_gmail, monkeypatch
):
    constructor = Mock()
    monkeypatch.setattr(execution_context, "EmailDiscovery", constructor)
    session = Mock(spec=boto3.Session)
    build_email_discovery(
        dynamodb=dynamodb,
        environment={
            **_SETTINGS,
            "GMAIL_CREDENTIALS_REFERENCE": "/test/oauth",
        },
        aws_session=session,
    )
    reader = constructor.call_args.kwargs["reader"]

    with pytest.raises(AuthenticationError) as failure:
        reader.get_client("different-connection")

    assert failure.value.code == "invalid_connection"
    session.client.assert_not_called()
    mock_gmail.assert_not_called()


def test_overlap_route_uses_the_statement_settings(dynamodb, monkeypatch):
    constructor = Mock()
    monkeypatch.setattr(execution_context, "EmailDiscovery", constructor)
    session = Mock(spec=boto3.Session)
    ssm = session.client.return_value = aws_client("ssm")
    ssm.get_parameter.return_value = {
        "Parameter": {"Value": json.dumps({"label": ["", "cards/a"]})}
    }
    build_email_discovery(
        dynamodb=dynamodb,
        environment={
            **_SETTINGS,
            "STATEMENT_PASSWORDS_REFERENCE": "/test/statements",
        },
        aws_session=session,
    )
    session.client.assert_not_called()

    resolve = constructor.call_args.kwargs["resolve_prefix"]

    assert resolve("label") == "cards/a"
    assert resolve("missing") is None


def test_extraction_takes_the_path_from_the_label_table(dynamodb, monkeypatch):
    constructor = Mock()
    monkeypatch.setattr(execution_context, "EmailExtraction", constructor)
    dynamodb.get_items.return_value = [
        {
            "connection_id": "connection",
            "Label_Name": "label",
            "s3_path": "cards/new",
        }
    ]
    session = Mock(spec=boto3.Session)
    session.client.side_effect = aws_client
    build_email_extraction(
        dynamodb=dynamodb, environment=_SETTINGS, aws_session=session
    )
    wired = constructor.call_args.kwargs

    settings = wired["statement_settings"].get_settings(
        wired["connection"], "label"
    )

    assert settings.s3_prefix == "cards/new"
    dynamodb.get_items.assert_called_once_with("labels")
