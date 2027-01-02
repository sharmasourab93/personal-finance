"""Exercise Gmail API requests, retries, pagination, and discovery."""

import json
import logging
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from google.auth.exceptions import RefreshError
from googleapiclient.http import HttpRequest
from httplib2 import Response

from email_reader.core.errors import AuthenticationError, GmailReaderError
from email_reader.gmail import GmailReader


@pytest.fixture
def gmail():
    users = Mock()
    provider = Mock()
    provider.get_client.return_value.users.return_value = users
    return GmailReader(provider), users


def request_for(response):
    request = Mock()
    request.execute.return_value = response
    return request


@pytest.mark.parametrize(
    ("options", "query"),
    [
        ({}, ""),
        ({"query": "  before:2020/01/01  "}, "before:2020/01/01"),
        ({"unread_only": True}, "is:unread"),
        ({"attachments_only": True}, "has:attachment"),
        (
            {
                "query": "from:a OR from:b",
                "unread_only": True,
                "exclude_attachments": True,
            },
            "(from:a OR from:b) is:unread -has:attachment",
        ),
        ({"query": "   "}, ""),
    ],
)
def test_message_list_preserves_selection_and_gmail_query(
    gmail, options, query
):
    reader, users = gmail
    list_request = users.messages.return_value.list
    list_request.return_value = request_for({"messages": [{"id": "first"}]})

    assert reader.list_messages(
        "account", "Exact Label", "page", max_results=1, **options
    ) == {"messages": [{"id": "first"}]}

    kwargs = dict(
        userId="me",
        labelIds=["Exact Label"],
        pageToken="page",
        maxResults=1,
        includeSpamTrash=True,
    )
    if query:
        kwargs["q"] = query
    list_request.assert_called_once_with(**kwargs)
    list_request.return_value.execute.assert_called_once_with(num_retries=3)


@pytest.mark.parametrize(
    ("label_id", "options", "reason"),
    [
        (" ", {}, "single_label_required"),
        (["first", "second"], {}, "single_label_required"),
        ("label", {"max_results": True}, "invalid_message_query"),
        ("label", {"max_results": 0}, "invalid_message_query"),
        ("label", {"max_results": 501}, "invalid_message_query"),
        ("label", {"max_results": "500"}, "invalid_message_query"),
        ("label", {"query": 6}, "invalid_message_query"),
        ("label", {"unread_only": None}, "invalid_message_query"),
        ("label", {"exclude_attachments": "true"}, "invalid_message_query"),
        ("label", {"attachments_only": None}, "invalid_message_query"),
        (
            "label",
            {"attachments_only": True, "exclude_attachments": True},
            "conflicting_attachment_filters",
        ),
    ],
)
def test_invalid_list_request_is_rejected_before_api(
    gmail, label_id, options, reason
):
    reader, users = gmail
    with pytest.raises(GmailReaderError) as error:
        reader.list_messages("account", label_id, **options)

    assert error.value.code == reason
    assert not users.mock_calls


def test_iterator_pages_lazily_and_keeps_filters_and_deadline(gmail, caplog):
    reader, users = gmail
    list_request = users.messages.return_value.list
    list_request.side_effect = [
        request_for(
            {
                "messages": [{"id": "PRIVATE-first"}],
                "nextPageToken": "PRIVATE-cursor-next",
            }
        ),
        request_for({"nextPageToken": "PRIVATE-cursor-empty"}),
        request_for({"messages": [{"id": "PRIVATE-last"}]}),
    ]
    check_time = Mock()

    with caplog.at_level(logging.DEBUG):
        messages = reader.iter_messages(
            "PRIVATE-connection",
            "PRIVATE-label",
            "PRIVATE-cursor-start",
            query="PRIVATE-query",
            attachments_only=True,
            check_time=check_time,
        )
        assert not users.mock_calls
        check_time.assert_not_called()
        assert next(messages) == {"id": "PRIVATE-first"}
        check_time.assert_called_once_with()
        assert list_request.call_count == 1
        assert list(messages) == [{"id": "PRIVATE-last"}]

    common = dict(
        userId="me",
        labelIds=["PRIVATE-label"],
        maxResults=500,
        includeSpamTrash=True,
        q="(PRIVATE-query) has:attachment",
    )
    assert list_request.call_args_list == [
        call(**common, pageToken=token)
        for token in (
            "PRIVATE-cursor-start",
            "PRIVATE-cursor-next",
            "PRIVATE-cursor-empty",
        )
    ]
    assert check_time.call_args_list == [call(), call(), call()]
    assert "next_page=2" in caplog.text
    assert "next_page=3" in caplog.text
    assert "pages=3" in caplog.text
    assert "PRIVATE-" not in repr(
        [record.__dict__ for record in caplog.records]
    )


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ({"messages": {}}, "invalid_gmail_response"),
        ({"messages": [None]}, "invalid_gmail_response"),
        ({"messages": [{"id": 5}]}, "invalid_gmail_response"),
        ({"nextPageToken": []}, "invalid_gmail_response"),
        ({"nextPageToken": ""}, "invalid_gmail_response"),
        ({"nextPageToken": "PRIVATE-start"}, "invalid_gmail_pagination"),
    ],
)
def test_iteration_rejects_malformed_page_or_repeated_cursor(
    gmail, caplog, payload, reason
):
    reader, users = gmail
    list_request = users.messages.return_value.list
    list_request.return_value = request_for(payload)

    with pytest.raises(GmailReaderError) as error:
        list(reader.iter_messages("account", "label", "PRIVATE-start"))

    assert error.value.code == reason
    assert "PRIVATE-start" not in caplog.text
    assert list_request.call_count == 1


def test_deadline_abort_prevents_the_next_request(gmail):
    reader, users = gmail
    list_request = users.messages.return_value.list
    list_request.return_value = request_for(
        {"messages": [{"id": "first"}], "nextPageToken": "next"}
    )
    timeout = RuntimeError("deadline reached")
    messages = reader.iter_messages(
        "account", "label", check_time=Mock(side_effect=[None, timeout])
    )

    assert next(messages) == {"id": "first"}
    with pytest.raises(RuntimeError) as error:
        next(messages)

    assert error.value is timeout
    assert list_request.call_count == 1


def test_resolve_label_matches_exact_name_and_rejects_multiple_labels(gmail):
    reader, users = gmail
    label_list = users.labels.return_value.list
    label_list.return_value = request_for(
        {
            "labels": [
                None,
                {"name": "exact", "id": "wrong"},
                {"name": "Exact", "id": "right"},
            ],
        }
    )
    assert reader.resolve_label_ids("account", ["Exact"]) == {"Exact": "right"}
    with pytest.raises(GmailReaderError) as missing:
        reader.resolve_label_id("account", "EXACT")
    with pytest.raises(GmailReaderError) as multiple:
        reader.resolve_label_ids("account", ["Exact", "exact"])
    assert missing.value.code == "configured_label_not_found"
    assert multiple.value.code == "single_label_required"
    assert label_list.call_args_list == [call(userId="me"), call(userId="me")]


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (RuntimeError("PRIVATE-transport"), "gmail_request_failed"),
        (RefreshError("PRIVATE-token"), "oauth_refresh_failed"),
        *[
            (SimpleNamespace(status=status), reason)
            for status, reason in [
                (400, "gmail_request_failed"),
                (401, "gmail_unauthorized"),
                (403, "gmail_access_denied_or_rate_limited"),
                (404, "message_not_found"),
                (429, "gmail_temporarily_unavailable"),
                (500, "gmail_temporarily_unavailable"),
                (503, "gmail_temporarily_unavailable"),
                ([], "gmail_request_failed"),
            ]
        ],
    ],
)
def test_sdk_failures_map_to_fixed_reason_without_provider_data(
    gmail, caplog, failure, reason
):
    reader, users = gmail
    if isinstance(failure, SimpleNamespace):
        response = failure
        failure = RuntimeError("PRIVATE-response")
        failure.resp = response
    users.messages.return_value.get.return_value.execute.side_effect = failure

    with pytest.raises(GmailReaderError) as error:
        reader.get_message_metadata("PRIVATE-connection", "PRIVATE-message")

    assert error.value.code == reason
    assert reason in caplog.text
    assert "PRIVATE-" not in str(error.value)
    assert "PRIVATE-" not in repr(
        [record.__dict__ for record in caplog.records]
    )


def test_typed_errors_retain_identity_and_invalid_api_response_is_rejected(
    gmail,
):
    reader, users = gmail
    request = users.labels.return_value.list.return_value
    denied = AuthenticationError("oauth_invalid_grant")
    request.execute.side_effect = [denied, ["unexpected"]]

    with pytest.raises(AuthenticationError) as actual:
        reader.get_labels("account")
    assert actual.value is denied
    with pytest.raises(GmailReaderError) as invalid:
        reader.get_labels("account")
    assert invalid.value.code == "invalid_gmail_response"


@pytest.mark.parametrize(
    ("statuses", "delays"),
    [([200], []), ([503, 429, 200], [0.5, 1.0]), ([503] * 4, [0.5, 1.0, 2.0])],
)
def test_native_sdk_retries_and_redacts_wire_data(
    gmail, caplog, monkeypatch, statuses, delays
):
    _, users = gmail
    monkeypatch.setattr(
        logging.getLogger("googleapiclient.http"), "disabled", False
    )
    provider = Mock()
    provider.get_client.return_value.users.return_value = users
    reader = GmailReader(provider)
    transport = Mock()
    transport.request.side_effect = [
        (
            Response({"status": str(status)}),
            (
                b'{"labels": []}'
                if status == 200
                else b'{"error": {"message": "PRIVATE-response"}}'
            ),
        )
        for status in statuses
    ]
    uri = "https://example.invalid/gmail?search=PRIVATE-query"
    request = HttpRequest(
        transport,
        lambda _, body: json.loads(body),
        uri,
        headers={"authorization": "Bearer PRIVATE-token"},
    )
    sleeps = []
    request._rand = lambda: 0.25
    request._sleep = sleeps.append
    users.labels.return_value.list.return_value = request

    with caplog.at_level(logging.DEBUG):
        if statuses[-1] == 200:
            assert reader.get_labels("PRIVATE-connection") == []
        else:
            with pytest.raises(GmailReaderError) as error:
                reader.get_labels("PRIVATE-connection")
            assert error.value.code == "gmail_temporarily_unavailable"
            assert "PRIVATE-" not in str(error.value)

    assert sleeps == delays
    assert transport.request.call_count == len(statuses)
    for forwarded in transport.request.call_args_list:
        assert forwarded.args[:2] == (uri, "GET")
        assert (
            forwarded.kwargs["headers"]["authorization"]
            == "Bearer PRIVATE-token"
        )
    retry_logs = [
        record
        for record in caplog.records
        if record.getMessage().startswith("Retrying Gmail API request")
    ]
    assert len(retry_logs) == len(delays)
    for attempt, record in enumerate(retry_logs, start=1):
        assert f"retry={attempt}" in record.getMessage()
        assert record.levelno == logging.WARNING
    assert "PRIVATE-" not in repr(
        [record.__dict__ for record in caplog.records]
    )


def test_history_pages_deduplicate_and_skip_deleted_or_moved_messages(
    gmail, caplog
):
    reader, users = gmail
    users.labels.return_value.list.return_value = request_for(
        {
            "labels": [{"name": "Bank", "id": "bank-id"}],
        }
    )
    histories = users.history.return_value.list
    histories.side_effect = [
        request_for(
            {
                "history": [
                    {
                        "messages": [{"id": "keep"}],
                        "messagesDeleted": [{"message": {"id": "deleted"}}],
                    }
                ],
                "nextPageToken": "PRIVATE-history-cursor",
            }
        ),
        request_for(
            {
                "history": [
                    {
                        "messagesAdded": [{"message": {"id": "keep"}}],
                        "labelsRemoved": [{"message": {"id": "moved"}}],
                        "labelsAdded": [{"message": {"id": "keep"}}],
                    }
                ],
                "historyId": "20",
            }
        ),
    ]
    deleted = RuntimeError("PRIVATE-deleted")
    deleted.resp = SimpleNamespace(status=404)
    get = users.messages.return_value.get
    get.side_effect = [
        Mock(execute=Mock(side_effect=deleted)),
        request_for(
            {
                "id": "keep",
                "labelIds": ["bank-id"],
                "historyId": "14",
                "internalDate": "1200",
                "payload": {
                    "mimeType": "text/plain",
                    "headers": [{"name": "From", "value": "synthetic sender"}],
                },
            }
        ),
        request_for({"id": "moved", "labelIds": []}),
    ]

    with caplog.at_level(logging.DEBUG):
        batch = reader.discover("account", "10", "Bank", Mock())
        assert batch.checkpoint == "20"
        get.assert_not_called()
        assert [
            (m.message_id, m.sync_token, m.sender) for m in batch.messages
        ] == [("keep", "14", "synthetic sender")]

    args = dict(
        userId="me", startHistoryId="10", labelId="bank-id", maxResults=500
    )
    assert histories.call_args_list == [
        call(**args),
        call(**args, pageToken="PRIVATE-history-cursor"),
    ]
    assert [entry.kwargs["id"] for entry in get.call_args_list] == [
        "deleted",
        "keep",
        "moved",
    ]
    assert "operation=list_history pages=2" in caplog.text
    assert "PRIVATE-" not in repr(
        [record.__dict__ for record in caplog.records]
    )


@pytest.mark.parametrize("start_history", [None, "expired"])
def test_discovery_captures_profile_checkpoint_before_full_scan(
    gmail, start_history
):
    reader, users = gmail
    users.labels.return_value.list.return_value = request_for(
        {
            "labels": [{"name": "Bank", "id": "bank-id"}],
        }
    )
    history = users.history.return_value.list
    expired = RuntimeError("synthetic expired checkpoint")
    expired.resp = SimpleNamespace(status=404)
    history.return_value.execute.side_effect = expired
    users.getProfile.return_value = request_for({"historyId": "30"})
    users.messages.return_value.list.return_value = request_for({})

    batch = reader.discover("account", start_history, "Bank", Mock())

    assert batch.checkpoint == "30"
    assert list(batch.messages) == []
    assert history.call_count == (0 if start_history is None else 1)
    profile_call = call.getProfile(userId="me", fields="historyId")
    scan_call = call.messages().list(
        userId="me",
        labelIds=["bank-id"],
        maxResults=500,
        includeSpamTrash=True,
    )
    assert users.mock_calls.index(profile_call) < users.mock_calls.index(
        scan_call
    )


def test_discovery_does_not_fall_back_when_history_is_unavailable(gmail):
    reader, users = gmail
    users.labels.return_value.list.return_value = request_for(
        {
            "labels": [{"name": "Bank", "id": "bank-id"}],
        }
    )
    failure = RuntimeError("synthetic temporary error")
    failure.resp = SimpleNamespace(status=503)
    users.history.return_value.list.return_value.execute.side_effect = failure

    with pytest.raises(GmailReaderError) as error:
        reader.discover("account", "10", "Bank", Mock())

    assert error.value.code == "gmail_temporarily_unavailable"
    users.getProfile.assert_not_called()
    users.messages.assert_not_called()


def _bank_scan(users, metadata):
    """Find one message in a full scan, and return its metadata."""
    users.labels.return_value.list.return_value = request_for(
        {"labels": [{"name": "Bank", "id": "bank-id"}]}
    )
    users.getProfile.return_value = request_for({"historyId": "30"})
    messages = users.messages.return_value
    messages.list.return_value = request_for({"messages": [{"id": "first"}]})
    messages.get.return_value = metadata


def test_discovery_stops_when_a_message_is_temporarily_unavailable(gmail):
    reader, users = gmail
    failure = RuntimeError("synthetic temporary error")
    failure.resp = SimpleNamespace(status=503)
    _bank_scan(users, Mock(**{"execute.side_effect": failure}))

    batch = reader.discover("account", None, "Bank", Mock())

    # Skipping it would move the checkpoint past a message that exists.
    with pytest.raises(GmailReaderError) as error:
        list(batch.messages)
    assert error.value.code == "gmail_temporarily_unavailable"


@pytest.mark.parametrize(
    "altered", [{"internalDate": "later"}, {"historyId": ""}]
)
def test_discovery_rejects_a_message_with_malformed_metadata(gmail, altered):
    reader, users = gmail
    metadata = {
        "id": "first",
        "labelIds": ["bank-id"],
        "historyId": "20",
        "internalDate": "1234",
        "payload": {"mimeType": "text/plain", "headers": []},
    }
    _bank_scan(users, request_for(metadata | altered))

    batch = reader.discover("account", None, "Bank", Mock())

    with pytest.raises(GmailReaderError) as error:
        list(batch.messages)
    assert error.value.code == "invalid_gmail_response"


def test_an_injected_client_works_without_the_google_sdk(gmail, monkeypatch):
    reader, users = gmail
    request = request_for({"labels": []})
    users.labels.return_value.list.return_value = request
    monkeypatch.setitem(sys.modules, "googleapiclient.http", None)

    assert reader.get_labels("account") == []
    request.execute.assert_called_once_with(num_retries=3)


def test_labels_rejects_malformed_collection(gmail):
    reader, users = gmail
    users.labels.return_value.list.return_value = request_for({"labels": {}})
    with pytest.raises(GmailReaderError) as error:
        reader.get_labels("account")
    assert error.value.code == "invalid_gmail_response"


@pytest.mark.parametrize(
    ("provider_reason", "expected"),
    [
        ("userRateLimitExceeded", "gmail_rate_limited"),
        ("rateLimitExceeded", "gmail_rate_limited"),
        ("insufficientPermissions", "gmail_access_denied"),
        ("domainPolicy", "gmail_access_denied"),
        ("unknown", "gmail_access_denied_or_rate_limited"),
    ],
)
def test_gmail_403_reports_only_known_reason_codes(
    gmail, caplog, provider_reason, expected
):
    reader, users = gmail
    failure = RuntimeError("PRIVATE-response")
    failure.resp = SimpleNamespace(status=403)
    failure.error_details = [
        {"reason": provider_reason, "message": "PRIVATE-detail"}
    ]
    users.messages.return_value.get.return_value.execute.side_effect = failure
    with pytest.raises(GmailReaderError) as raised:
        reader.get_message_metadata("fixture", "fixture")
    assert raised.value.code == expected
    assert "PRIVATE-" not in caplog.text
