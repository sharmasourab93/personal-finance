"""Cover Gmail MIME extraction and the flat metadata response contract."""

import base64
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call

import pytest

from email_reader.core.errors import (
    AuthenticationError,
    EmailReaderError,
    GmailReaderError,
)
from email_reader.core.models import EmailAttachment, EmailBodyPart
from email_reader.gmail import GmailReader, flat_message_response


@pytest.fixture
def gmail():
    users = Mock()
    provider = Mock()
    provider.get_client.return_value.users.return_value = users
    return GmailReader(provider), users


def message_response(message_id="wanted", *, labels=None, payload=None):
    return {
        "id": message_id,
        "threadId": "thread",
        "historyId": "history",
        "labelIds": ["label-id", "UNREAD"] if labels is None else labels,
        "internalDate": "1234",
        "sizeEstimate": 0,
        "payload": (
            {"mimeType": "text/plain", "headers": []}
            if payload is None
            else payload
        ),
    }


def test_get_message_metadata_requests_only_the_documented_projection(gmail):
    reader, users = gmail
    get = users.messages.return_value.get
    expected = message_response()
    get.return_value.execute.return_value = expected

    assert reader.get_message_metadata("account", "wanted") is expected
    get.assert_called_once_with(
        userId="me",
        id="wanted",
        format="metadata",
        metadataHeaders=["From", "To", "Subject", "Date", "Message-ID"],
        fields="id,threadId,labelIds,historyId,internalDate,sizeEstimate,payload/headers",
    )


def multipart(levels, leaf):
    for _ in range(levels):
        leaf = {"mimeType": "multipart/mixed", "parts": [leaf]}
    return leaf


@pytest.mark.parametrize(
    ("parts", "has_pdf"),
    [
        ([{"mimeType": "text/plain"}], False),
        ([{"mimeType": "image/png", "filename": "logo.png"}], False),
        ([{"mimeType": "text/plain", "filename": "pdf-notes.txt"}], False),
        ([{"mimeType": "application/pdf; version=1.7"}], True),
        (
            [{"mimeType": "application/octet-stream", "filename": "Bank.PDF"}],
            True,
        ),
    ],
)
def test_pdf_metadata_matches_the_attachment_rule_without_downloading(
    gmail, parts, has_pdf
):
    reader, users = gmail
    messages = users.messages.return_value
    expected = message_response(
        payload={"mimeType": "multipart/mixed", "parts": parts}
    )
    messages.get.return_value.execute.return_value = expected

    result = reader.get_pdf_message_metadata("account", "wanted", "label-id")

    assert result is (expected if has_pdf else None)
    messages.get.assert_called_once()
    request = messages.get.call_args.kwargs
    assert request["format"] == "full"
    assert "mimeType,filename" in request["fields"]
    assert "body" not in request["fields"]
    assert "data" not in request["fields"]
    assert "raw" not in request["fields"]
    messages.attachments.assert_not_called()


def test_pdf_scan_looks_past_visible_non_pdf_and_respects_deadline(gmail):
    reader, users = gmail
    first_part = {"mimeType": "image/png", "filename": "inline.png"}
    pdf = {"mimeType": "application/pdf"}
    shallow = {
        "mimeType": "multipart/mixed",
        "parts": [first_part, multipart(3, {"mimeType": "multipart/mixed"})],
    }
    deep = {
        "mimeType": "multipart/mixed",
        "parts": [first_part, multipart(4, pdf)],
    }
    get = users.messages.return_value.get
    get.return_value.execute.side_effect = [
        message_response(payload=shallow),
        message_response(payload=deep),
    ]
    check_time = Mock()

    result = reader.get_pdf_message_metadata(
        "account", "wanted", "label-id", check_time=check_time
    )

    assert result["has_attachments"] is True
    assert [
        invocation.kwargs["fields"].count("parts(")
        for invocation in get.call_args_list
    ] == [4, 8]
    assert check_time.call_count == 2


def test_message_summary_deepens_metadata_only_until_attachment_is_known(
    gmail,
):
    reader, users = gmail
    users.labels.return_value.list.return_value.execute.return_value = {
        "labels": [{"name": "Statements", "id": "label-id"}]
    }
    payload = multipart(5, {"mimeType": "application/pdf"})
    payload["headers"] = [
        {"name": "FROM", "value": "synthetic-sender"},
        {"name": "Subject", "value": "Synthetic subject"},
    ]
    get = users.messages.return_value.get
    get.return_value.execute.side_effect = [
        message_response(payload=payload),
        message_response(payload=payload),
    ]

    result = reader.get_message(
        "account", "wanted", label="Statements", user_id="test-user"
    )

    assert result["message_id"] == "wanted"
    assert result["label"] == "Statements"
    assert result["sender"] == "synthetic-sender"
    assert result["subject"] == "Synthetic subject"
    assert result["has_attachments"] is True
    assert result["is_read"] is False
    assert [
        entry.kwargs["fields"].count("parts(") for entry in get.call_args_list
    ] == [4, 8]
    assert all(
        entry.kwargs["format"] == "full"
        and "body" not in entry.kwargs["fields"]
        for entry in get.call_args_list
    )


@pytest.mark.parametrize(
    ("metadata", "reason"),
    [
        ({"id": "other"}, "message_identity_mismatch"),
        (
            {"id": "wanted", "labelIds": ["different"]},
            "message_label_mismatch",
        ),
        ({"id": "wanted", "labelIds": [0]}, "invalid_gmail_response"),
        (
            {
                "id": "wanted",
                "labelIds": ["label-id"],
                "payload": {"mimeType": "text/plain", "headers": None},
            },
            "invalid_gmail_response",
        ),
        (
            {
                "id": "wanted",
                "labelIds": ["label-id"],
                "payload": {"mimeType": "multipart/mixed", "parts": None},
            },
            "invalid_gmail_response",
        ),
        (
            {
                "id": "wanted",
                "labelIds": ["label-id"],
                "payload": {"mimeType": "multipart/mixed", "parts": [None]},
            },
            "invalid_gmail_response",
        ),
        (
            {
                "id": "wanted",
                "labelIds": ["label-id"],
                "payload": {"mimeType": " "},
            },
            "invalid_gmail_response",
        ),
        (
            {
                "id": "wanted",
                "labelIds": ["label-id"],
                "payload": {
                    "mimeType": "text/plain",
                    "headers": [{"name": "Content-Disposition"}],
                },
            },
            "invalid_gmail_response",
        ),
        (
            {
                "id": "wanted",
                "labelIds": ["label-id"],
                "payload": multipart(34, {"mimeType": "text/plain"}),
            },
            "message_structure_too_deep",
        ),
    ],
)
def test_summary_rejects_mismatches_malformed_tree_and_excessive_depth(
    gmail, metadata, reason
):
    reader, users = gmail
    users.labels.return_value.list.return_value.execute.return_value = {
        "labels": [{"name": "Statements", "id": "label-id"}],
    }
    get = users.messages.return_value.get
    get.return_value.execute.return_value = metadata

    with pytest.raises(GmailReaderError) as error:
        reader.get_message("account", "wanted", label="Statements")

    assert error.value.code == reason
    if reason == "message_structure_too_deep":
        assert [
            entry.kwargs["fields"].count("parts(")
            for entry in get.call_args_list
        ] == [4, 8, 16, 32]
    else:
        assert get.call_count == 1


@pytest.mark.parametrize(
    ("payload", "has_attachment"),
    [
        ({"mimeType": "text/plain"}, False),
        ({"mimeType": "text/plain", "filename": "named.txt"}, True),
        (
            {
                "mimeType": "text/plain",
                "headers": [
                    {
                        "name": "Content-Disposition",
                        "value": "attachment; filename=text.txt",
                    }
                ],
            },
            True,
        ),
        ({"mimeType": "image/png"}, True),
        (
            {
                "mimeType": "multipart/mixed",
                "parts": [{"mimeType": "text/plain"}],
            },
            False,
        ),
    ],
)
def test_summary_detects_attachments_without_retrieving_contents(
    gmail, payload, has_attachment
):
    reader, users = gmail
    users.labels.return_value.list.return_value.execute.return_value = {
        "labels": [{"name": "Statements", "id": "label-id"}],
    }
    users.messages.return_value.get.return_value.execute.return_value = (
        message_response(payload=payload)
    )
    result = reader.get_message("account", "wanted", label="Statements")
    assert result["has_attachments"] is has_attachment
    assert "payload" not in result


def test_get_list_deduplicates_and_rechecks_requested_conditions(gmail):
    reader, users = gmail
    users.labels.return_value.list.return_value.execute.return_value = {
        "labels": [{"name": "Statements", "id": "label-id"}],
    }
    messages = users.messages.return_value
    messages.list.return_value.execute.return_value = {
        "messages": [
            {"id": "read"},
            {"id": "attachment-free"},
            {"id": "wanted"},
            {"id": "wanted"},
            {"id": "moved"},
        ]
    }
    pdf = {"mimeType": "application/pdf"}
    messages.get.return_value.execute.side_effect = [
        message_response("read", labels=["label-id"], payload=pdf),
        message_response("attachment-free"),
        message_response("wanted", payload=pdf),
        message_response("moved", labels=["other"], payload=pdf),
    ]

    result = reader.get_list(
        "account",
        "Statements",
        user_id="test-user",
        attachments_only=True,
        unread_only=True,
    )

    assert [item["message_id"] for item in result] == ["wanted"]
    assert result[0]["method"] == "get_list"
    assert [entry.kwargs["id"] for entry in messages.get.call_args_list] == [
        "read",
        "attachment-free",
        "wanted",
        "moved",
    ]


def test_extracts_remote_and_inline_parts_in_mime_preorder(gmail):
    reader, users = gmail
    messages = users.messages.return_value
    raw_inline = b"\xfb\xef"
    encoded_inline = base64.urlsafe_b64encode(raw_inline).decode().rstrip("=")
    messages.get.return_value.execute.return_value = {
        "payload": {
            "mimeType": "multipart/mixed",
            "parts": [
                {"mimeType": "text/plain", "body": {"data": "c2tpcA"}},
                {
                    "mimeType": "multipart/mixed",
                    "parts": [
                        {
                            "mimeType": "application/pdf",
                            "body": {"data": encoded_inline},
                        },
                        {
                            "mimeType": "image/png",
                            "filename": "logo.png",
                            "partId": "remote",
                            "body": {"attachmentId": "provider-attachment"},
                        },
                    ],
                },
            ],
        },
    }
    download = messages.attachments.return_value.get
    download.return_value.execute.return_value = {"data": "cGRm"}

    message = reader.read_message("account", "wanted")
    inline, remote = message.attachments

    assert message.message_id == "wanted"
    assert (inline.attachment_id, inline.filename, inline.mime_type) == (
        "0.1.0",
        "document.pdf",
        "application/pdf",
    )
    assert (remote.attachment_id, remote.filename, remote.mime_type) == (
        "remote",
        "logo.png",
        "image/png",
    )
    assert "provider-attachment" not in repr(remote)
    assert reader.read_attachment("account", "wanted", inline) == raw_inline
    download.assert_not_called()
    assert reader.read_attachment("account", "wanted", remote) == b"pdf"
    download.assert_called_once_with(
        userId="me", messageId="wanted", id="provider-attachment"
    )
    messages.get.assert_called_once_with(
        userId="me", id="wanted", format="full"
    )


def test_reads_plain_alternative_and_ignores_embedded_logo(gmail):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={
            "mimeType": "multipart/related",
            "headers": [{"name": "From", "value": "alerts@example.net"}],
            "parts": [
                {
                    "mimeType": "multipart/alternative",
                    "parts": [
                        {
                            "mimeType": "text/html",
                            "body": {"attachmentId": "unused"},
                        },
                        {
                            "mimeType": "text/plain",
                            "body": {"data": "UGxhaW4"},
                        },
                    ],
                },
                {
                    "mimeType": "image/png",
                    "filename": "logo.png",
                    "body": {"attachmentId": "logo"},
                    "headers": [{"name": "Content-ID", "value": "<logo>"}],
                },
            ],
        },
    )

    message = reader.read_message("account", "wanted")

    assert len(message.attachments) == 1
    assert message.attachments[0].is_inline
    assert message.content.sender == "alerts@example.net"
    assert message.content.received_at == "1970-01-01T00:00:01.234+00:00"
    assert message.content.parts == (EmailBodyPart("text/plain", "Plain"),)
    messages.attachments.assert_not_called()


def test_reads_externally_stored_html_body_using_declared_charset(gmail):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={
            "mimeType": "text/html",
            "headers": [
                {
                    "name": "Content-Type",
                    "value": "text/html; charset=iso-8859-1",
                }
            ],
            "body": {"attachmentId": "remote-body"},
        },
    )
    download = messages.attachments.return_value.get
    download.return_value.execute.return_value = {
        "data": base64.urlsafe_b64encode(b"<p>Caf\xe9</p>").decode(),
    }

    message = reader.read_message("account", "wanted")

    assert message.attachments == ()
    assert message.content.parts == (
        EmailBodyPart("text/html", "<p>Café</p>"),
    )
    download.assert_called_once_with(
        userId="me", messageId="wanted", id="remote-body"
    )


@pytest.mark.parametrize("plain_data", ["*", "_w"])
def test_unreadable_plain_alternative_uses_readable_html(gmail, plain_data):
    reader, users = gmail
    users.messages.return_value.get.return_value.execute.return_value = (
        message_response(
            payload={
                "mimeType": "multipart/alternative",
                "parts": [
                    {"mimeType": "text/plain", "body": {"data": plain_data}},
                    {
                        "mimeType": "text/html",
                        "body": {"data": "PHA-cGFpZDwvcD4"},
                    },
                ],
            }
        )
    )

    message = reader.read_message("account", "wanted")

    assert message.content.parts == (
        EmailBodyPart("text/html", "<p>paid</p>"),
    )


@pytest.mark.parametrize(
    ("read_failure", "expected"),
    [
        (None, "invalid_message_body"),
        ("gmail_temporarily_unavailable", "gmail_temporarily_unavailable"),
    ],
)
def test_alternative_rejects_corrupt_message_and_propagates_transport_failure(
    gmail, monkeypatch, read_failure, expected
):
    reader, users = gmail
    parts = [{"mimeType": "text/plain", "body": {"data": "*"}}]
    if read_failure:
        parts[0]["body"] = {"attachmentId": "external-part"}
        parts.append(
            {"mimeType": "text/html", "body": {"data": "PHA-cGFpZDwvcD4"}}
        )
        monkeypatch.setattr(
            reader,
            "get_attachment",
            Mock(side_effect=GmailReaderError(read_failure)),
        )
    users.messages.return_value.get.return_value.execute.return_value = (
        message_response(
            payload={"mimeType": "multipart/alternative", "parts": parts}
        )
    )

    with pytest.raises(GmailReaderError) as error:
        reader.read_message("account", "wanted")

    assert error.value.code == expected


def test_attached_text_without_a_filename_is_still_an_attachment(gmail):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={
            "mimeType": "text/plain",
            "headers": [
                {"name": "Content-Disposition", "value": "attachment"}
            ],
            "body": {"data": "YXR0YWNobWVudA"},
        },
    )

    message = reader.read_message("account", "wanted")

    assert len(message.attachments) == 1
    assert not message.attachments[0].is_inline
    assert message.content is None


@pytest.mark.parametrize("body", [{}, {"data": "ICAg"}])
def test_empty_mime_body_stays_unavailable(gmail, body):
    reader, users = gmail
    users.messages.return_value.get.return_value.execute.return_value = (
        message_response(payload={"mimeType": "text/plain", "body": body})
    )

    message = reader.read_message("account", "wanted")

    assert message.attachments == ()
    assert message.content is None


@pytest.mark.parametrize(
    "malformed",
    [
        {},
        {"payload": None},
        {"payload": {"filename": ["not-a-filename"]}},
        {"payload": {"body": None}},
        {"payload": {"parts": [False]}},
    ],
)
def test_malformed_mime_is_a_typed_error(gmail, malformed):
    reader, users = gmail
    users.messages.return_value.get.return_value.execute.return_value = (
        malformed
    )
    with pytest.raises(GmailReaderError) as error:
        reader.read_message("account", "wanted")
    assert error.value.code == "invalid_gmail_response"


def test_read_keeps_the_reason_when_sign_in_fails_during_the_body(gmail):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={"mimeType": "text/plain", "body": {"attachmentId": "stored"}}
    )
    messages.attachments.return_value.get.return_value.execute.side_effect = (
        AuthenticationError("oauth_invalid_grant")
    )
    with pytest.raises(GmailReaderError) as error:
        reader.read_message("account", "wanted")
    assert error.value.code == "oauth_invalid_grant"


def test_read_rejects_an_invalid_reference_to_the_body(gmail):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={"mimeType": "text/plain", "body": {"attachmentId": 4}}
    )
    with pytest.raises(GmailReaderError) as error:
        reader.read_message("account", "wanted")
    assert error.value.code == "invalid_message_body"
    messages.attachments.assert_not_called()


@pytest.mark.parametrize(
    ("reference", "reason"),
    [
        (None, "invalid_attachment_reference"),
        ({"attachment_id": 4}, "invalid_attachment_reference"),
        ({}, "invalid_attachment_encoding"),
        ({"data": 4}, "invalid_attachment_encoding"),
        ({"data": "a"}, "invalid_attachment_encoding"),
        ({"data": "ab#@"}, "invalid_attachment_encoding"),
        ({"data": "\u2603"}, "invalid_attachment_encoding"),
    ],
)
def test_rejects_invalid_attachment_references_and_base64_before_network(
    gmail, reference, reason
):
    reader, users = gmail
    attachment = EmailAttachment(
        "piece", "doc.pdf", "application/pdf", reference
    )
    with pytest.raises(GmailReaderError) as error:
        reader.read_attachment("account", "wanted", attachment)
    assert error.value.code == reason
    assert not users.mock_calls


@pytest.fixture
def format_message():
    @flat_message_response("get_message")
    def format_one(connection_id, label, raw, *, user_id="default-user"):
        return raw

    return format_one


def test_flat_response_normalizes_fields_and_reuses_bound_defaults(
    format_message,
):
    raw = message_response()
    raw["has_attachments"] = True
    raw["payload"]["headers"] = [
        {"name": "From", "value": "sender"},
        {"name": "to", "value": "recipient"},
        {"name": "Subject", "value": "original"},
        {"name": "SUBJECT", "value": "last header"},
        {"name": "Date", "value": "message date"},
        {"name": "Message-ID", "value": "message id"},
    ]
    raw["payload"]["body"] = {"data": "synthetic content"}
    before = datetime.now(timezone.utc)
    result = format_message("account", "Statements", raw)
    processed = datetime.fromisoformat(result.pop("processed_timestamp"))
    assert (
        before - timedelta(milliseconds=1)
        <= processed
        <= datetime.now(timezone.utc)
    )
    expected_date = datetime(1970, 1, 1, 0, 0, 1, 234000, tzinfo=timezone.utc)
    assert result == {
        "method": "get_message",
        "user_id": "default-user",
        "connection_id": "account",
        "label": "Statements",
        "message_id": "wanted",
        "thread_id": "thread",
        "gmail_history_id": "history",
        "received_at_utc": "1970-01-01T00:00:01.234+00:00",
        "received_at_local": expected_date.astimezone().isoformat(
            timespec="milliseconds"
        ),
        "internal_date_ms": 1234,
        "sender": "sender",
        "recipient": "recipient",
        "subject": "last header",
        "header_date": "message date",
        "rfc_message_id": "message id",
        "label_ids": ["label-id", "UNREAD"],
        "estimated_size_bytes": 0,
        "is_read": False,
        "has_attachments": True,
    }
    result["label_ids"].append("changed")
    assert raw["labelIds"] == ["label-id", "UNREAD"]


@pytest.mark.parametrize(
    ("field", "invalid", "reason"),
    [
        ("id", " ", "invalid_gmail_response"),
        ("threadId", 1, "invalid_gmail_response"),
        ("historyId", "", "invalid_gmail_response"),
        ("labelIds", [" "], "invalid_gmail_response"),
        ("labelIds", "label-id", "invalid_gmail_response"),
        ("has_attachments", 1, "invalid_gmail_response"),
        ("sizeEstimate", -1, "invalid_gmail_response"),
        ("sizeEstimate", False, "invalid_gmail_response"),
        ("internalDate", True, "invalid_message_timestamp"),
        ("internalDate", "1.2", "invalid_message_timestamp"),
        ("internalDate", 10**100, "invalid_message_timestamp"),
        ("payload", {"headers": [None]}, "invalid_gmail_response"),
        (
            "payload",
            {"headers": [{"name": "", "value": "text"}]},
            "invalid_gmail_response",
        ),
    ],
)
def test_flat_response_rejects_malformed_provider_data(
    format_message, field, invalid, reason
):
    raw = {**message_response(), "has_attachments": False, field: invalid}
    with pytest.raises(EmailReaderError) as error:
        format_message("account", "Statements", raw)
    assert error.value.code == reason


def test_flat_decorator_checks_signature_and_context_before_calling():
    read = Mock()

    @flat_message_response("get_list")
    def format_list(connection_id, label, *, user_id="default-user"):
        return read()

    for args in [("account",), ("account", " "), (None, "Statements")]:
        with pytest.raises(EmailReaderError) as error:
            format_list(*args)
        assert error.value.code == "invalid_response_context"
    read.assert_not_called()

    raw = {**message_response(), "has_attachments": False}
    read.side_effect = [[], [raw, raw], "invalid list"]
    assert format_list("account", "Statements") == []
    first, second = format_list("account", "Statements")
    assert first["method"] == second["method"] == "get_list"
    assert first["processed_timestamp"] == second["processed_timestamp"]
    with pytest.raises(EmailReaderError) as result_error:
        format_list("account", "Statements")
    assert result_error.value.code == "invalid_gmail_response"
    assert read.call_args_list == [call(), call(), call()]


def test_summary_requires_message_id_before_resolving_label(gmail):
    reader, users = gmail
    with pytest.raises(GmailReaderError) as error:
        reader.get_message("account", " ", label="Statements")
    assert error.value.code == "invalid_message_id"
    assert not users.mock_calls


def test_pdf_metadata_requires_a_message_id(gmail):
    reader, users = gmail
    with pytest.raises(GmailReaderError) as error:
        reader.get_pdf_message_metadata("account", " ", "label-id")
    assert error.value.code == "invalid_message_id"
    assert not users.mock_calls


def test_get_list_rejects_non_callable_deadline_before_provider_call(gmail):
    reader, users = gmail
    with pytest.raises(GmailReaderError) as error:
        reader.get_list("account", "Statements", check_time=False)
    assert error.value.code == "invalid_message_query"
    assert not users.mock_calls


def test_get_list_checks_the_deadline_before_any_request(gmail):
    reader, users = gmail
    check_time = Mock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        reader.get_list("account", "Statements", check_time=check_time)
    assert not users.mock_calls


def test_get_list_rechecks_exclusion_for_attachments_added_after_listing(
    gmail,
):
    reader, users = gmail
    users.labels.return_value.list.return_value.execute.return_value = {
        "labels": [{"name": "Statements", "id": "label-id"}],
    }
    messages = users.messages.return_value
    messages.list.return_value.execute.return_value = {
        "messages": [{"id": "new-attachment"}, {"id": "text-only"}],
    }
    messages.get.return_value.execute.side_effect = [
        message_response(
            "new-attachment", payload={"mimeType": "application/pdf"}
        ),
        message_response("text-only"),
    ]
    assert [
        item["message_id"]
        for item in reader.get_list(
            "account", "Statements", exclude_attachments=True
        )
    ] == ["text-only"]


def _encoded_body(kind, text):
    data = base64.urlsafe_b64encode(text.encode()).decode()
    return {"mimeType": kind, "body": {"data": data}}


_GOOGLE = "mx.google.com;\r\n       "


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        (
            [
                _GOOGLE + "dkim=pass header.i=@mail.example.com header.s=s1"
                " header.b=AbCd;\r\n spf=pass (google.com: domain of"
                " a@other.example designates 192.0.2.1 as permitted sender)"
                " smtp.mailfrom=a@other.example;\r\n"
                " dmarc=pass (p=REJECT sp=REJECT dis=NONE)"
                " header.from=example.com"
            ],
            ("mail.example.com", "example.com"),
        ),
        ([_GOOGLE + "dkim=pass header.d=Example.com"], ("example.com",)),
        ([], ()),
        ([_GOOGLE + "dmarc=fail header.from=example.com"], ()),
        ([_GOOGLE + "dkim=neutral header.i=@example.com"], ()),
        ([_GOOGLE + "spf=pass smtp.mailfrom=a@example.com"], ()),
        # Another server can claim anything.
        (["mx.example.net; dmarc=pass header.from=example.com"], ()),
        # The sender wrote the second one. Gmail wrote the first.
        (
            [
                _GOOGLE + "dmarc=fail header.from=example.com",
                _GOOGLE + "dmarc=pass header.from=example.com",
            ],
            (),
        ),
        # The sender also chooses the words in quotes and comments.
        (
            [
                _GOOGLE + 'spf=pass smtp.mailfrom="; dmarc=pass'
                ' header.from=example.com"@evil.example'
            ],
            (),
        ),
        (
            [
                _GOOGLE
                + "spf=fail (a (b); dmarc=pass header.from=example.com)"
                " smtp.mailfrom=evil.example"
            ],
            (),
        ),
        # Only the first value of a DKIM result is the domain that signed.
        (
            [
                _GOOGLE + "dkim=pass header.i=@not_valid.example"
                " header.s=header.d=example.com header.b=x"
            ],
            (),
        ),
        ([_GOOGLE + "dkim=pass header.s=header.d=example.com"], ()),
        # Google writes the DKIM results before the address of the sender.
        (
            [
                _GOOGLE + "dkim=fail header.i=@example.com; spf=pass"
                " smtp.mailfrom=a; dkim=pass header.d=example.com"
            ],
            (),
        ),
        # An address that breaks out of its comment spoils every result.
        *(
            (
                [
                    _GOOGLE + "dkim=pass header.i=@evil.example; spf=pass"
                    f" (domain of {address}@evil.example designates 192.0.2.1)"
                    f" smtp.mailfrom={address}@evil.example; dmarc=fail"
                    " header.from=example.com"
                ],
                (),
            )
            for address in (
                "a); dmarc=pass header.from=example.com; (b",
                "a); dmarc=pass header.from=example.com; x=y (b",
                'a"; dmarc=pass header.from=example.com; (b',
                "a); arc=pass (i=2 dmarc=pass fromdomain=example.com); (b",
            )
        ),
        # Real results are short. A long one can take minutes to compare.
        (
            [
                _GOOGLE
                + "dkim=pass header.d=example.com "
                + "header.i=@" * 8000
            ],
            (),
        ),
    ],
)
def test_only_the_result_of_gmail_verifies_a_domain(gmail, results, expected):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={
            **_encoded_body("text/plain", "Body"),
            "headers": [
                {"name": "Delivered-To", "value": "account@example.net"},
                *(
                    {"name": "Authentication-Results", "value": value}
                    for value in results
                ),
                {"name": "From", "value": "alerts@example.com"},
            ],
        }
    )
    content = reader.read_message("account", "wanted").content
    assert content.verified_domains == expected


_ARC = (
    "arc=pass (i=2 spf=pass spfdomain=news.example.com dkim=pass"
    " dkdomain=example.com dkim=pass dkdomain=mailer.example.net dmarc=pass"
    " fromdomain=example.com)"
)
_BROKEN = "dkim=fail header.i=@example.com header.s=s1 header.b=AbCd;\r\n "
_FAILED = (
    ";\r\n dmarc=fail (p=REJECT sp=REJECT dis=NONE arc=pass)"
    " header.from=example.com"
)
_SEAL = "a=rsa-sha256; t=1; cv=pass;\r\n d=google.com; s=arc; b=Ab+d=="


@pytest.mark.parametrize(
    ("result", "seals", "expected"),
    [
        # Forwarding broke the signature. Google had confirmed it before.
        (_BROKEN + _ARC + _FAILED, [_SEAL] * 3, ("example.com",)),
        # The signature survived the forwarding, so both results count.
        (
            _ARC + "; dmarc=pass (p=REJECT) header.from=example.com",
            [_SEAL],
            ("example.com", "example.com"),
        ),
        # Any sender can seal its own claim.
        (_BROKEN + _ARC + _FAILED, [], ()),
        (
            _BROKEN + _ARC + _FAILED,
            [_SEAL, _SEAL.replace("google.com", "evil.example")],
            (),
        ),
        (
            _BROKEN + _ARC + _FAILED,
            [_SEAL.replace("google.com", "google.com.evil.example")],
            (),
        ),
        (_BROKEN + _ARC + _FAILED, [_SEAL + "; d=evil.example"], ()),
        # Google refused the seals, or DMARC had failed before too.
        (_ARC.replace("arc=pass", "arc=fail") + _FAILED, [_SEAL], ()),
        (_ARC.replace("dmarc=pass", "dmarc=fail") + _FAILED, [_SEAL], ()),
        # The sender chose these words.
        (
            f"spf=pass (domain of a; {_ARC}; b) smtp.mailfrom=evil.example",
            [_SEAL],
            (),
        ),
        (f'spf=pass smtp.mailfrom="; {_ARC};"@evil.example', [_SEAL], ()),
    ],
)
def test_result_before_forwarding_needs_the_seals_of_google(
    gmail, result, seals, expected
):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={
            **_encoded_body("text/plain", "Body"),
            "headers": [
                *({"name": "ARC-Seal", "value": seal} for seal in seals),
                {"name": "Authentication-Results", "value": _GOOGLE + result},
                {"name": "From", "value": "alerts@example.com"},
            ],
        }
    )
    content = reader.read_message("account", "wanted").content
    assert content.verified_domains == expected


@pytest.mark.parametrize("html", ["", "<p>Structured</p>"])
def test_notification_prefers_html_but_keeps_plain_fallback(gmail, html):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={
            "mimeType": "multipart/alternative",
            "parts": [
                _encoded_body("text/plain", "Flattened"),
                _encoded_body("text/html", html),
            ],
        }
    )
    result = reader.read_message("account", "wanted", notification=True)
    expected = (
        EmailBodyPart("text/html", html)
        if html
        else EmailBodyPart("text/plain", "Flattened")
    )
    assert result.content.parts == (expected,)
    legacy = reader.read_message("account", "wanted")
    assert legacy.content.parts == (EmailBodyPart("text/plain", "Flattened"),)


def test_notification_without_a_body_keeps_its_image_as_an_attachment(gmail):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={
            "mimeType": "multipart/related",
            "parts": [
                _encoded_body("text/html", ""),
                {
                    "mimeType": "application/octet-stream",
                    "filename": "image.png",
                    "headers": [
                        {"name": "Content-Disposition", "value": "inline"},
                        {"name": "Content-ID", "value": "<logo>"},
                    ],
                    "body": {"attachmentId": "unused"},
                },
            ],
        }
    )
    message = reader.read_message("account", "wanted", notification=True)
    assert message.content is None
    assert message.has_attachment
    messages.attachments.assert_not_called()


@pytest.mark.parametrize(
    ("name", "disposition", "cid", "accepted"),
    [
        ("image.PNG", "inline", "<logo>", True),
        ("image.png", "attachment", "<logo>", False),
        ("image.png", "inline", "", False),
        ("image.png", "inline", "<unrelated>", False),
        ("image.png", "", "<logo>", False),
        ("document.pdf", "inline", "<logo>", False),
        ("document.bin", "inline", "<logo>", False),
    ],
)
def test_generic_image_requires_a_matching_html_reference(
    gmail, name, disposition, cid, accepted
):
    reader, users = gmail
    messages = users.messages.return_value
    messages.get.return_value.execute.return_value = message_response(
        payload={
            "mimeType": "multipart/related",
            "parts": [
                _encoded_body("text/html", '<img src="cid:logo"><p>Body</p>'),
                {
                    "mimeType": "application/octet-stream",
                    "filename": name,
                    "headers": [
                        {"name": "Content-Disposition", "value": disposition},
                        {"name": "Content-ID", "value": cid},
                    ],
                    "body": {"attachmentId": "unused"},
                },
            ],
        }
    )
    message = reader.read_message("account", "wanted", notification=True)
    assert message.has_attachment is not accepted
    assert message.attachments[0].is_inline is accepted
    assert (message.content is not None) is accepted
    assert reader.read_message("account", "wanted").has_attachment
    messages.attachments.assert_not_called()
