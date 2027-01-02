"""Unit tests for metadata projection and per-label discovery checkpoints."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from email_reader.core.errors import (
    DiscoveryError,
    DynamoDBConditionFailedError,
    DynamoDBError,
    EmailReaderError,
    GmailReaderError,
)
from email_reader.core.models import EmailAttachment, EmailMessage
from email_reader.dynamodb import EmailReaderDynamoDBApi
from email_reader.email_discovery import EmailDiscovery
from email_reader.gmail import GmailReader

_CONNECTION = "fixture-account"
_LABELS_TABLE = "fixture-labels"
_TRANSACTIONS_TABLE = "fixture-transactions"
# After the new emails, a scan looks back 90 days, in milliseconds.
_LOOK_BACK = 90 * 24 * 60 * 60 * 1000


_BANK = "Bank/ICICI"
_NOTIFICATIONS = {"event_type": "EMAIL_DISCOVERY", "has_attachment": False}
_NAMES = {
    "bank": _BANK,
    "cards": "Bank/HDFC/CCExpense",
    "updates": "Bank/HDFC/Update",
    "icici-card": "Bank/ICICI/ICICI-CC",
}


def label(label_id="bank", **extra):
    row = {
        "connection_id": _CONNECTION,
        "label_id": label_id,
        "Label_Name": _NAMES.get(label_id, "Bank/SBI"),
        "is_pdf": True,
        "is_email_notif": True,
    }
    return row | extra


def message(message_id="message-1", timestamp="3000", *label_ids):
    return {
        "id": message_id,
        "threadId": "fixture-thread",
        "historyId": "100",
        "labelIds": list(label_ids) or ["bank"],
        "internalDate": timestamp,
        "sizeEstimate": 128,
        "payload": {
            "headers": [
                {"name": "fRoM", "value": "sender@example.invalid"},
                {"name": "tO", "value": "recipient@example.invalid"},
                {"name": "Subject", "value": "Fixture statement"},
                {"name": "DATE", "value": "fixture date"},
                {"name": "Message-ID", "value": "<fixture@example.invalid>"},
            ],
            "body": {"data": "fixture bytes that must not be stored"},
        },
    }


@pytest.fixture
def store():
    store = Mock(spec_set=EmailReaderDynamoDBApi)
    store.get_items.return_value = [label()]
    store.insert_email.return_value = True
    store.get_email.return_value = None
    return store


@pytest.fixture
def reader():
    reader = Mock(spec_set=GmailReader)
    reader.iter_messages.return_value = iter([{"id": "message-1"}])
    reader.get_message_metadata.return_value = message()
    reader.get_pdf_message_metadata.return_value = None
    reader.read_message.return_value = EmailMessage("message-1", ())
    return reader


@pytest.fixture(autouse=True)
def pauses(monkeypatch):
    """Record waits instead of sleeping."""
    sleep = Mock()
    monkeypatch.setattr("email_reader.email_discovery.sleep", sleep)
    monkeypatch.setattr("email_reader.email_discovery.monotonic", lambda: 0.0)
    return sleep


@pytest.fixture
def discovery(store, reader):
    return build_discovery(store, reader)


def build_discovery(store, reader, **overrides):
    settings = {
        "labels_table": _LABELS_TABLE,
        "transactions_table": _TRANSACTIONS_TABLE,
        "connection_id": _CONNECTION,
    }
    return EmailDiscovery(
        dynamodb=store, reader=reader, **(settings | overrides)
    )


@pytest.mark.parametrize(
    "invalid",
    [
        {"labels_table": ""},
        {"labels_table": _TRANSACTIONS_TABLE},
        {"transactions_table": None},
        {"connection_id": " "},
    ],
)
def test_rejects_invalid_configuration_before_io(store, reader, invalid):
    with pytest.raises(EmailReaderError) as raised:
        build_discovery(store, reader, **invalid)

    assert raised.value.code == "invalid_discovery_configuration"
    assert store.mock_calls == reader.mock_calls == []


@pytest.mark.parametrize(
    "event",
    [
        {},
        {"has_attachment": False, "connection_id": "other"},
        {"has_attachment": False, "connection_ids": [_CONNECTION]},
        {"has_attachment": False, "labels": ["bank"]},
        {"has_attachment": False, "label": None},
        {"has_attachment": False, "label": []},
        {"has_attachment": False, "label": " "},
        {"label": _BANK},
        {"has_attachment": None},
        {"has_attachment": "true"},
        {"has_attachment": 1},
    ],
)
def test_rejects_unsupported_selection_before_io(
    discovery, store, reader, event
):
    with pytest.raises(EmailReaderError) as raised:
        discovery.run(event)

    assert raised.value.code == "invalid_discovery_selection"
    assert store.mock_calls == reader.mock_calls == []


def test_exact_label_name_and_connection_scope(discovery, store, reader):
    store.get_items.return_value = [
        label("foreign", connection_id="other", Label_Name=_BANK),
        label("lower", Label_Name=_BANK.lower()),
        label("bank"),
    ]

    result = discovery.run(
        {"connection_id": _CONNECTION, "label": _BANK, "has_attachment": False}
    )

    assert result == {
        "status": "COMPLETED",
        "connection_id": _CONNECTION,
        "labels": [
            {
                "label_id": "bank",
                "registered": 1,
                "skipped": 0,
                "max_timestamp": 3000,
            }
        ],
    }
    reader.iter_messages.assert_called_once()
    assert reader.iter_messages.call_args.args == (_CONNECTION, "bank")
    assert not reader.iter_messages.call_args.kwargs.get("attachments_only")
    assert store.insert_email.call_args.args[1]["selected_label"] == _BANK
    assert (
        store.update_fields.call_args.kwargs["conditions"]["Label_Name"]
        == _BANK
    )


def test_pdf_only_discovery_keeps_checkpoint_if_candidates_do_not_qualify(
    discovery, store, reader
):
    store.get_items.return_value = [
        label(PdfProcessed=True, pdf_max_timestamp=2000)
    ]
    reader.iter_messages.return_value = iter(
        [{"id": "other-file"}, {"id": "moved"}, {"id": "deleted"}]
    )
    reader.get_pdf_message_metadata.side_effect = [
        None,
        GmailReaderError("message_label_mismatch"),
        GmailReaderError("message_not_found"),
    ]

    result = discovery.run({"label": _BANK, "has_attachment": True})

    assert result["labels"] == [
        {
            "label_id": "bank",
            "registered": 0,
            "skipped": 3,
            "max_timestamp": 2000,
        }
    ]
    assert reader.iter_messages.call_args.kwargs["attachments_only"] is True
    reader.get_message_metadata.assert_not_called()
    store.insert_email.assert_not_called()
    store.update_fields.assert_not_called()


def test_pdf_metadata_failure_blocks_checkpoint_and_registration(
    discovery, store, reader
):
    reader.get_pdf_message_metadata.side_effect = GmailReaderError(
        "message_structure_too_deep"
    )

    with pytest.raises(DiscoveryError) as raised:
        discovery.run({"label": _BANK, "has_attachment": True})

    assert raised.value.failures[0]["code"] == "message_structure_too_deep"
    store.insert_email.assert_not_called()
    store.update_fields.assert_not_called()


@pytest.mark.parametrize(
    "error",
    ["message_structure_too_deep", "invalid_gmail_response"],
)
def test_one_bad_message_does_not_hold_back_the_others(
    discovery, store, reader, caplog, error
):
    checkpoint = _LOOK_BACK + 1000
    store.get_items.return_value = [
        label(Processed=True, max_timestamp=checkpoint)
    ]
    reader.iter_messages.side_effect = [
        iter([{"id": "bad"}, {"id": "good"}]),
        iter([{"id": "late"}]),
        iter([{"id": "bad"}, {"id": "good"}]),
        iter(()),
    ]
    reader.get_message_metadata.side_effect = [
        GmailReaderError(error),
        message("good", _LOOK_BACK + 3000),
        message("late", _LOOK_BACK),
    ]

    with pytest.raises(DiscoveryError) as raised:
        discovery.run(_NOTIFICATIONS)

    # They are saved, also one that got its label late. The scan still fails
    # so that a person sees the bad one.
    assert [
        item.args[1]["message_id"]
        for item in store.insert_email.call_args_list
    ] == ["good", "late"]
    assert [row["code"] for row in raised.value.failures] == [error]
    assert "message_id=bad" in caplog.text
    # The checkpoint stays, so the next scan finds the bad one again.
    store.update_fields.assert_not_called()

    store.get_email.side_effect = lambda table, connection, message_id: (
        {"internal_date_ms": _LOOK_BACK + 3000}
        if message_id == "good"
        else None
    )
    reader.get_message_metadata.side_effect = [
        message("bad", _LOOK_BACK + 2000)
    ]
    discovery.run(_NOTIFICATIONS)
    assert store.insert_email.call_args.args[1]["message_id"] == "bad"
    assert store.update_fields.call_args.args[2] == {
        "Processed": True,
        "max_timestamp": _LOOK_BACK + 3000,
    }


def test_a_label_with_two_unreadable_emails_fails_once(
    discovery, store, reader
):
    """One is new, and the other got its label late."""
    saved = _two_labels(store, reader, late=2)
    metadata = reader.get_message_metadata.side_effect

    def broken(connection_id, message_id):
        if message_id in ("bank-new", "bank-0"):
            raise GmailReaderError("invalid_gmail_response")
        return metadata(connection_id, message_id)

    reader.get_message_metadata.side_effect = broken
    with pytest.raises(DiscoveryError) as raised:
        discovery.run(_NOTIFICATIONS)
    assert [row["label_id"] for row in raised.value.failures] == ["bank"]
    assert sorted(saved()) == ["bank-1", "cards-0", "cards-1", "cards-new"]
    # Only the checkpoint of the label without an unreadable new email moves.
    store.update_fields.assert_called_once()
    assert store.update_fields.call_args.args[1]["label_id"] == "cards"


def test_a_problem_of_the_mailbox_still_stops_the_scan(
    discovery, store, reader
):
    reader.iter_messages.return_value = iter([{"id": "one"}, {"id": "two"}])
    reader.get_message_metadata.side_effect = GmailReaderError(
        "gmail_temporarily_unavailable"
    )
    with pytest.raises(DiscoveryError):
        discovery.run(_NOTIFICATIONS)
    # It is tried again, but the next message is not.
    assert {
        item.args[1] for item in reader.get_message_metadata.call_args_list
    } == {"one"}


def test_an_email_that_was_labelled_late_is_found(discovery, store, reader):
    """It is older than the checkpoint, which never moves back."""
    checkpoint = 2 * _LOOK_BACK
    store.get_items.return_value = [
        label(Processed=True, max_timestamp=checkpoint)
    ]
    reader.iter_messages.side_effect = [
        iter(()),
        iter([{"id": "late"}, {"id": "old"}, {"id": "new"}]),
    ]
    reader.get_message_metadata.side_effect = [
        message("late", _LOOK_BACK),
        message("old", _LOOK_BACK - 1),
        # It arrived since, so the next scan for new emails finds it.
        message("new", checkpoint),
    ]

    result = discovery.run(_NOTIFICATIONS)

    first, second = (
        item.kwargs["query"] for item in reader.iter_messages.call_args_list
    )
    assert first == f"after:{checkpoint // 1000 - 1}"
    assert second == (
        f"after:{_LOOK_BACK // 1000 - 1} before:{checkpoint // 1000 + 1}"
    )
    store.insert_email.assert_called_once()
    assert store.insert_email.call_args.args[1]["message_id"] == "late"
    assert result["labels"][0]["registered"] == 1
    assert result["labels"][0]["max_timestamp"] == checkpoint
    store.update_fields.assert_not_called()


def _two_labels(store, reader, late):
    """Two scanned labels: one new email each, and late ones in both."""
    checkpoint = 2 * _LOOK_BACK
    store.get_items.return_value = [
        label(name, Processed=True, max_timestamp=checkpoint, is_pdf=False)
        for name in ("bank", "cards")
    ]

    def listed(connection_id, label_id, *, query, **kwargs):
        if "before:" in query:
            return iter([{"id": f"{label_id}-{n}"} for n in range(late)])
        return iter([{"id": f"{label_id}-new"}])

    def metadata(connection_id, message_id):
        label_id, kind = message_id.split("-")
        moved = 5000 if kind == "new" else -5000
        return message(message_id, checkpoint + moved, label_id)

    reader.iter_messages.side_effect = listed
    reader.get_message_metadata.side_effect = metadata
    return lambda: [
        item.args[1]["message_id"]
        for item in store.insert_email.call_args_list
    ]


def test_new_emails_of_every_label_come_before_the_look_back(
    discovery, store, reader
):
    saved = _two_labels(store, reader, late=1)
    result = discovery.run(_NOTIFICATIONS)
    assert saved()[:2] == ["bank-new", "cards-new"]
    assert sorted(saved()[2:]) == ["bank-0", "cards-0"]
    assert [row["registered"] for row in result["labels"]] == [2, 2]


def test_looking_back_never_uses_up_the_time_of_the_scan(
    discovery, store, reader, pauses, caplog
):
    """Many old emails may not stop the scan or its checkpoints."""
    left = [900_000.0]

    def pause(seconds):
        left[0] -= seconds * 1000

    pauses.side_effect = pause
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: left[0])
    saved = _two_labels(store, reader, late=5000)

    result = discovery.run(_NOTIFICATIONS, context)

    assert result["status"] == "COMPLETED"
    assert saved()[:2] == ["bank-new", "cards-new"]
    assert store.update_fields.call_count == 2
    assert sum(row["registered"] for row in result["labels"]) == len(saved())
    assert 100_000 < left[0] < 120_000
    stopped = [
        row
        for row in caplog.records
        if getattr(row, "event", "") == "discovery_look_back_stopped"
    ]
    assert len(stopped) == 1


def test_each_month_looks_back_from_another_label(
    discovery, store, reader, monkeypatch
):
    first = []
    for month in (1, 2):
        store.insert_email.reset_mock()
        saved = _two_labels(store, reader, late=1)
        clock = Mock(wraps=datetime)
        clock.now.return_value = datetime(2026, month, 25, tzinfo=timezone.utc)
        monkeypatch.setattr("email_reader.email_discovery.datetime", clock)
        discovery.run(_NOTIFICATIONS)
        first.append(saved()[2])
    assert sorted(first) == ["bank-0", "cards-0"]


def test_an_unreadable_late_email_fails_only_its_label(
    discovery, store, reader
):
    _two_labels(store, reader, late=1)
    metadata = reader.get_message_metadata.side_effect

    def broken(connection_id, message_id):
        if message_id == "bank-0":
            raise GmailReaderError("invalid_gmail_response")
        return metadata(connection_id, message_id)

    reader.get_message_metadata.side_effect = broken
    with pytest.raises(DiscoveryError) as raised:
        discovery.run(_NOTIFICATIONS)
    assert [row["label_id"] for row in raised.value.failures] == ["bank"]
    # The new emails of both labels are saved, and so are their checkpoints.
    assert store.update_fields.call_count == 2


@pytest.mark.parametrize(
    "stopped_by", ["insufficient_execution_time", "gmail_rate_limited"]
)
def test_an_unreadable_late_email_is_reported_when_the_look_back_stops(
    discovery, store, reader, stopped_by
):
    saved = _two_labels(store, reader, late=3)
    metadata = reader.get_message_metadata.side_effect

    def broken(connection_id, message_id):
        if message_id.endswith("-1"):
            raise GmailReaderError("invalid_gmail_response")
        if message_id.endswith("-2"):
            raise GmailReaderError(stopped_by)
        return metadata(connection_id, message_id)

    reader.get_message_metadata.side_effect = broken
    with pytest.raises(DiscoveryError) as raised:
        discovery.run(_NOTIFICATIONS)
    assert {
        (row["label_id"], row["code"]) for row in raised.value.failures
    } == {
        ("bank", "invalid_gmail_response"),
        ("cards", "invalid_gmail_response"),
    }
    # Everything that could be read is saved, and so are the checkpoints.
    assert sorted(saved()) == ["bank-0", "bank-new", "cards-0", "cards-new"]
    assert store.update_fields.call_count == 2


def test_pdf_scan_cannot_skip_older_transactions_on_the_same_label(
    discovery, store, reader
):
    row = label(Processed=True, max_timestamp=_LOOK_BACK + 1000)
    store.get_items.side_effect = lambda table: [dict(row)]

    def update(table_name, key, fields, *, conditions):
        row.update(fields)

    store.update_fields.side_effect = update
    reader.iter_messages.side_effect = [
        iter([{"id": "statement"}]),
        iter([{"id": "transaction"}]),
        iter(()),
    ]
    reader.get_pdf_message_metadata.side_effect = [
        message("statement", _LOOK_BACK + 6000),
        None,
    ]
    reader.get_message_metadata.return_value = message(
        "transaction", _LOOK_BACK + 3000
    )

    discovery.run({"label": _BANK, "has_attachment": True})
    discovery.run({"label": _BANK, "has_attachment": False})

    assert [
        request.args[1]["message_id"]
        for request in store.insert_email.call_args_list
    ] == ["statement", "transaction"]
    assert row["max_timestamp"] == _LOOK_BACK + 3000
    assert row["pdf_max_timestamp"] == _LOOK_BACK + 6000
    assert store.update_fields.call_args_list[0].kwargs["conditions"] == {
        "Label_Name": _BANK,
        "PdfProcessed": None,
        "pdf_max_timestamp": None,
    }
    assert (
        reader.iter_messages.call_args_list[1].kwargs["query"]
        == f"after:{_LOOK_BACK // 1000}"
    )


def test_missing_requested_label_and_unconfigured_connection(
    discovery, store, reader
):
    store.get_items.return_value = [label(connection_id="another-account")]

    with pytest.raises(EmailReaderError) as raised:
        discovery.run({"label": _BANK, "has_attachment": False})
    assert raised.value.code == "label_not_configured"
    assert discovery.run(_NOTIFICATIONS) == {
        "status": "COMPLETED",
        "connection_id": _CONNECTION,
        "labels": [],
    }
    assert reader.mock_calls == []
    store.update_fields.assert_not_called()


def test_projection_is_metadata_only_and_checkpoint_is_last(
    discovery, store, reader
):
    reader.get_message_metadata.return_value = message(
        "message-1", 3000, "bank", "UNREAD"
    )
    result = discovery.run(_NOTIFICATIONS)

    assert result["labels"][0]["max_timestamp"] == 3000
    reader.get_message_metadata.assert_called_once_with(
        _CONNECTION, "message-1"
    )
    table, stored = store.insert_email.call_args.args
    assert table == _TRANSACTIONS_TABLE
    instant = "1970-01-01T00:00:03.000+00:00"
    local_time = datetime.fromisoformat(instant).astimezone()
    processed = datetime.fromisoformat(stored["processed_timestamp"])
    assert processed.utcoffset() == timedelta(0)
    assert processed > datetime.fromisoformat(instant)
    assert stored == {
        "connection_id": _CONNECTION,
        "message_id": "message-1",
        "provider": "gmail",
        "label_id": "bank",
        "selected_label": _BANK,
        "processing_type": "NOTIFICATION",
        "label_ids": ["bank", "UNREAD"],
        "thread_id": "fixture-thread",
        "gmail_history_id": "100",
        "internal_date_ms": 3000,
        "received_at": instant,
        "received_at_utc": instant,
        "received_at_local": local_time.isoformat(timespec="milliseconds"),
        "estimated_size_bytes": 128,
        "is_read": False,
        "has_attachment": False,
        "sender": "sender@example.invalid",
        "recipient": "recipient@example.invalid",
        "subject": "Fixture statement",
        "header_date": "fixture date",
        "rfc_message_id": "<fixture@example.invalid>",
        "processed_timestamp": stored["processed_timestamp"],
    }
    assert store.method_calls == [
        call.get_items(_LABELS_TABLE),
        call.get_email(_TRANSACTIONS_TABLE, _CONNECTION, "message-1"),
        call.insert_email(_TRANSACTIONS_TABLE, stored),
        call.update_fields(
            _LABELS_TABLE,
            {"connection_id": _CONNECTION, "label_id": "bank"},
            {"Processed": True, "max_timestamp": 3000},
            conditions={
                "Label_Name": _BANK,
                "Processed": None,
                "max_timestamp": None,
            },
        ),
    ]


@pytest.mark.parametrize(
    "cutoff",
    [
        _LOOK_BACK + 2001,
        Decimal(_LOOK_BACK + 2001),
        str(_LOOK_BACK + 2001),
        "1970-04-01T01:00:02.001+01:00",
    ],
)
def test_incremental_boundary_retains_duplicates_but_ignores_old_missing_and_moved(
    discovery, store, reader, cutoff
):
    store.get_items.return_value = [
        label(Processed=True, max_timestamp=cutoff)
    ]
    reader.iter_messages.side_effect = [
        iter(
            {"id": identifier}
            for identifier in ("old", "boundary", "new", "moved", "deleted")
        ),
        iter(()),
    ]
    reader.get_message_metadata.side_effect = [
        message("old", _LOOK_BACK + 2000),
        message("boundary", _LOOK_BACK + 2001),
        message("new", _LOOK_BACK + 2500),
        message("moved", _LOOK_BACK + 3000, "another-label"),
        GmailReaderError("message_not_found"),
    ]
    store.insert_email.side_effect = [True, False]

    result = discovery.run(_NOTIFICATIONS)

    assert (
        reader.iter_messages.call_args_list[0].kwargs["query"]
        == f"after:{_LOOK_BACK // 1000 + 1}"
    )
    assert [
        item.args[1]["message_id"]
        for item in store.insert_email.call_args_list
    ] == [
        "boundary",
        "new",
    ]
    assert result["labels"] == [
        {
            "label_id": "bank",
            "registered": 1,
            "skipped": 4,
            "max_timestamp": _LOOK_BACK + 2500,
        },
    ]
    assert (
        store.update_fields.call_args.args[2]["max_timestamp"]
        == _LOOK_BACK + 2500
    )
    assert (
        store.update_fields.call_args.kwargs["conditions"]["max_timestamp"]
        == cutoff
    )


@pytest.mark.parametrize(
    ("record", "expected_query", "returned_checkpoint", "expected_fields"),
    [
        (label(), None, None, {"Processed": True}),
        (
            label(Processed=False, max_timestamp=9999),
            None,
            None,
            {"Processed": True, "max_timestamp": 0},
        ),
        (
            label(Processed=True, max_timestamp=_LOOK_BACK + 9999),
            f"after:{_LOOK_BACK // 1000 + 8}",
            _LOOK_BACK + 9999,
            None,
        ),
        (label(Processed=True, max_timestamp=1), None, 1, None),
        (label(Processed=True, max_timestamp=0), None, None, None),
    ],
    ids=[
        "new-label",
        "reset-backfill",
        "unchanged",
        "subsecond",
        "zero-sentinel",
    ],
)
def test_empty_scan_preserves_or_clears_checkpoint(
    discovery,
    store,
    reader,
    record,
    expected_query,
    returned_checkpoint,
    expected_fields,
):
    store.get_items.return_value = [record]
    reader.iter_messages.return_value = iter(())

    result = discovery.run(_NOTIFICATIONS)

    first_list = reader.iter_messages.call_args_list[0]
    assert first_list.kwargs["query"] == expected_query
    assert result["labels"][0]["max_timestamp"] == returned_checkpoint
    store.insert_email.assert_not_called()
    if expected_fields is None:
        store.update_fields.assert_not_called()
    else:
        store.update_fields.assert_called_once_with(
            _LABELS_TABLE,
            {"connection_id": _CONNECTION, "label_id": "bank"},
            expected_fields,
            conditions={
                "Label_Name": _BANK,
                "Processed": record.get("Processed"),
                "max_timestamp": record.get("max_timestamp"),
            },
        )


@pytest.mark.parametrize(
    ("invalid", "reason"),
    [
        ({"label_id": None}, "invalid_label_configuration"),
        ({"is_pdf": None}, "invalid_label_configuration"),
        ({"is_email_notif": "true"}, "invalid_label_configuration"),
        ({"Label_Name": " "}, "invalid_label_configuration"),
        ({"Processed": 1}, "invalid_label_configuration"),
        ({"max_timestamp": None}, "invalid_label_configuration"),
        ({"max_timestamp": Decimal("3.5")}, "invalid_message_timestamp"),
    ],
)
def test_invalid_label_never_queries_provider(
    discovery, store, reader, invalid, reason
):
    store.get_items.return_value = [label() | invalid]

    with pytest.raises(DiscoveryError) as raised:
        discovery.run(_NOTIFICATIONS)

    assert raised.value.failures == [
        {
            "connection_id": _CONNECTION,
            "label_id": invalid.get("label_id", "bank") or "",
            "code": reason,
        }
    ]
    assert reader.mock_calls == []
    store.update_fields.assert_not_called()


@pytest.mark.parametrize(
    ("invalid", "reason"),
    [
        ({"id": "another-message"}, "message_identity_mismatch"),
        ({"labelIds": "bank"}, "invalid_gmail_response"),
        ({"labelIds": ["bank", ""]}, "invalid_gmail_response"),
        ({"threadId": ""}, "invalid_gmail_response"),
        ({"historyId": None}, "invalid_gmail_response"),
        ({"sizeEstimate": -1}, "invalid_gmail_response"),
        ({"sizeEstimate": True}, "invalid_gmail_response"),
        ({"payload": "body"}, "invalid_gmail_response"),
        ({"payload": {"headers": {}}}, "invalid_gmail_response"),
        (
            {"payload": {"headers": [{"name": "From", "value": 1}]}},
            "invalid_gmail_response",
        ),
        ({"internalDate": True}, "invalid_message_timestamp"),
        ({"internalDate": Decimal("NaN")}, "invalid_message_timestamp"),
        ({"internalDate": "2026-01-01T00:00:00"}, "invalid_message_timestamp"),
        ({"internalDate": "invalid"}, "invalid_message_timestamp"),
        ({"internalDate": 10**30}, "invalid_message_timestamp"),
    ],
)
def test_bad_metadata_is_not_registered_or_checkpointed(
    discovery, store, reader, invalid, reason
):
    reader.get_message_metadata.return_value = message() | invalid

    with pytest.raises(DiscoveryError) as raised:
        discovery.run(_NOTIFICATIONS)

    assert raised.value.failures[0]["code"] == reason
    store.insert_email.assert_not_called()
    store.update_fields.assert_not_called()


def test_stale_label_checkpoint_reports_conflict(discovery, store, reader):
    reader.iter_messages.return_value = iter(())
    store.update_fields.side_effect = DynamoDBConditionFailedError()

    with pytest.raises(DiscoveryError) as raised:
        discovery.run(_NOTIFICATIONS)

    assert raised.value.failures[0]["code"] == "dynamodb_condition_failed"
    store.insert_email.assert_not_called()


def test_throttled_insert_leaves_its_checkpoint_uncommitted_and_continues(
    discovery, store, reader
):
    store.get_items.return_value = [label("bank"), label("cards")]
    reader.iter_messages.side_effect = [
        iter([{"id": "bank"}]),
        iter([{"id": "cards"}]),
    ]
    reader.get_message_metadata.side_effect = [
        message("bank", 2000, "bank"),
        message("cards", 3000, "cards"),
    ]
    store.insert_email.side_effect = [
        DynamoDBError("dynamodb_throttled"),
        True,
    ]

    with pytest.raises(DiscoveryError) as raised:
        discovery.run(_NOTIFICATIONS)

    assert raised.value.failures == [
        {
            "connection_id": _CONNECTION,
            "label_id": "bank",
            "code": "dynamodb_throttled",
        }
    ]
    store.update_fields.assert_called_once()
    assert store.update_fields.call_args.args[1]["label_id"] == "cards"


@pytest.mark.parametrize(
    ("remaining", "expected_reads", "expected_writes", "stage"),
    [
        ([9999], 0, 0, "load_labels"),
        ([10000, 9999], 0, 0, "prepare_label"),
        ([10000, 10000, 9999], 0, 0, "read_message_metadata"),
        ([10000] * 3 + [9999], 1, 0, "read_message_metadata"),
        ([10000] * 4 + [9999], 1, 0, "register_email"),
        ([10000] * 5 + [9999], 1, 1, "update_checkpoint"),
    ],
)
def test_deadline_reserves_time_before_reads_writes_and_checkpoints(
    discovery,
    store,
    reader,
    caplog,
    remaining,
    expected_reads,
    expected_writes,
    stage,
):
    context = SimpleNamespace(
        get_remaining_time_in_millis=Mock(side_effect=remaining)
    )

    with pytest.raises(EmailReaderError) as raised:
        discovery.run(_NOTIFICATIONS, context)

    actual_code = (
        raised.value.failures[0]["code"]
        if isinstance(raised.value, DiscoveryError)
        else raised.value.code
    )
    assert actual_code == "insufficient_execution_time"
    assert reader.get_message_metadata.call_count == expected_reads
    assert store.insert_email.call_count == expected_writes
    store.update_fields.assert_not_called()
    error_record = next(
        row for row in caplog.records if row.event == "stage_failed"
    )
    assert error_record.stage == stage


def test_provider_errors_are_attributed_without_private_log_data(
    discovery, store, reader, caplog
):
    reason = "gmail_access_denied_or_rate_limited"
    store.get_items.return_value = [
        label(f"private-{value}", Label_Name=name)
        for value, name in zip(
            ("empty", "page", "metadata"), _NAMES.values(), strict=False
        )
    ]

    def fail_on_consumption():
        yield from ()
        raise GmailReaderError(reason)

    reader.iter_messages.side_effect = [
        iter(()),
        fail_on_consumption(),
        iter([{"id": "private-message"}]),
    ]
    reader.get_message_metadata.side_effect = GmailReaderError(reason)

    with caplog.at_level("INFO", logger="email_reader.email_discovery"):
        with pytest.raises(DiscoveryError) as raised:
            discovery.run(_NOTIFICATIONS)

    assert [failure["label_id"] for failure in raised.value.failures] == [
        "private-page",
        "private-metadata",
    ]
    store.update_fields.assert_called_once()
    assert [
        (record.stage, record.label_index, record.reason)
        for record in caplog.records
        if record.event == "stage_failed"
    ] == [("list_messages", 2, reason), ("read_message_metadata", 3, reason)]
    summary = caplog.records[-1]
    assert (summary.completed_labels, summary.failed_labels) == (1, 2)
    assert "private-" not in repr([vars(record) for record in caplog.records])


def test_unexpected_store_error_keeps_exception_identity_and_sanitizes_logs(
    discovery, store, reader, caplog
):
    error = RuntimeError("private-credential")
    store.get_items.side_effect = error

    with pytest.raises(RuntimeError) as raised:
        discovery.run(_NOTIFICATIONS)

    assert raised.value is error
    assert reader.mock_calls == []
    assert caplog.records[-1].stage == "load_labels"
    assert caplog.records[-1].reason == "RuntimeError"
    assert "private-credential" not in repr(vars(caplog.records[-1]))


@pytest.mark.parametrize("pdf_only", [False, True])
def test_late_page_failure_retries_from_the_previous_checkpoint(
    discovery, store, reader, pdf_only
):
    processed_field, timestamp_field = (
        ("PdfProcessed", "pdf_max_timestamp")
        if pdf_only
        else ("Processed", "max_timestamp")
    )
    store.get_items.return_value = [
        label(**{processed_field: True, timestamp_field: _LOOK_BACK + 1000})
    ]
    event = {"has_attachment": pdf_only}

    def failing_page_sequence():
        yield {"id": "first"}
        raise GmailReaderError("gmail_temporarily_unavailable")

    reader.iter_messages.side_effect = [
        failing_page_sequence(),
        iter([{"id": "first"}, {"id": "second"}]),
        iter(()),
    ]
    metadata = (
        reader.get_pdf_message_metadata
        if pdf_only
        else reader.get_message_metadata
    )
    metadata.side_effect = [
        message("first", _LOOK_BACK + 2000),
        message("first", _LOOK_BACK + 2000),
        message("second", _LOOK_BACK + 3000),
    ]
    store.insert_email.side_effect = [True, False, True]

    with pytest.raises(DiscoveryError) as raised:
        discovery.run(event)

    assert raised.value.failures[0]["code"] == "gmail_temporarily_unavailable"
    store.insert_email.assert_called_once()
    store.update_fields.assert_not_called()

    result = discovery.run(event)

    assert [
        operation.kwargs["query"]
        for operation in reader.iter_messages.call_args_list
    ] == [
        f"after:{_LOOK_BACK // 1000}",
        f"after:{_LOOK_BACK // 1000}",
        f"after:0 before:{_LOOK_BACK // 1000 + 2}",
    ]
    assert result["labels"] == [
        {
            "label_id": "bank",
            "registered": 1,
            "skipped": 1,
            "max_timestamp": _LOOK_BACK + 3000,
        }
    ]
    store.update_fields.assert_called_once_with(
        _LABELS_TABLE,
        {"connection_id": _CONNECTION, "label_id": "bank"},
        {processed_field: True, timestamp_field: _LOOK_BACK + 3000},
        conditions={
            "Label_Name": _BANK,
            processed_field: True,
            timestamp_field: _LOOK_BACK + 1000,
        },
    )


def test_flags_select_independent_scans(discovery, store, reader):
    store.get_items.return_value = [
        label("bank", is_pdf=False),
        label("cards", is_email_notif=False),
        label("updates", is_pdf=False, is_email_notif=False),
        label("untemplated", Label_Name="Bank/Other", is_pdf=False),
    ]
    reader.iter_messages.side_effect = lambda *args, **kwargs: iter(())

    notifications = discovery.run(_NOTIFICATIONS)
    pdfs = discovery.run({"has_attachment": True})

    assert [row["label_id"] for row in notifications["labels"]] == ["bank"]
    assert [row["label_id"] for row in pdfs["labels"]] == ["cards"]


@pytest.mark.parametrize(
    ("row", "has_attachment"),
    [
        (label(is_email_notif=False), False),
        (label(is_pdf=False), True),
        (label(Label_Name="Bank/Other"), False),
    ],
)
def test_ineligible_requested_label_is_rejected(
    discovery, store, reader, row, has_attachment
):
    store.get_items.return_value = [row]

    with pytest.raises(EmailReaderError) as raised:
        discovery.run(
            {"label": row["Label_Name"], "has_attachment": has_attachment}
        )

    assert raised.value.code == "label_not_eligible"
    assert reader.mock_calls == []


def test_notification_scan_leaves_pdf_messages_to_the_pdf_scan(
    discovery, store, reader
):
    pdf = EmailAttachment("1", "statement.pdf", "application/pdf")
    reader.read_message.return_value = EmailMessage("message-1", (pdf,))

    result = discovery.run(_NOTIFICATIONS)

    assert result["labels"][0]["skipped"] == 1
    store.insert_email.assert_not_called()
    assert store.update_fields.call_args.args[2] == {"Processed": True}


def test_pdf_registration_records_its_type_and_attachment(
    discovery, store, reader
):
    reader.get_pdf_message_metadata.return_value = message()

    discovery.run({"has_attachment": True})

    stored = store.insert_email.call_args.args[1]
    assert stored["processing_type"] == "PDF"
    assert stored["has_attachment"] is True


@pytest.mark.parametrize(
    ("attachment", "expected"),
    [
        (EmailAttachment("1", "logo.png", "image/png", is_inline=True), False),
        (EmailAttachment("1", "invite.ics", "text/calendar"), True),
    ],
)
def test_embedded_images_are_not_recorded_as_attachments(
    discovery, store, reader, attachment, expected
):
    reader.read_message.return_value = EmailMessage("message-1", (attachment,))

    discovery.run(_NOTIFICATIONS)

    stored = store.insert_email.call_args.args[1]
    assert stored["has_attachment"] is expected
    assert stored["processing_type"] == "NOTIFICATION"


@pytest.mark.parametrize("reverse", [False, True])
def test_child_label_wins_in_any_scan_order(store, reader, reverse):
    rows = [label("bank"), label("icici-card")]
    store.get_items.return_value = rows[::-1] if reverse else rows
    reader.iter_messages.side_effect = lambda *args, **kwargs: iter(
        [{"id": "message-1"}]
    )
    reader.get_message_metadata.return_value = message(
        "message-1", 3000, "bank", "icici-card"
    )

    build_discovery(store, reader).run(_NOTIFICATIONS)

    store.insert_email.assert_called_once()
    stored = store.insert_email.call_args.args[1]
    assert stored["selected_label"] == "Bank/ICICI/ICICI-CC"


def test_single_parent_run_leaves_the_message_for_its_child(
    discovery, store, reader
):
    store.get_items.return_value = [label("bank"), label("icici-card")]
    reader.get_message_metadata.return_value = message(
        "message-1", 3000, "bank", "icici-card"
    )

    discovery.run({"label": _BANK, "has_attachment": False})

    store.insert_email.assert_not_called()


@pytest.mark.parametrize("child_flag", [False, None])
def test_only_a_disabled_child_yields_to_its_parent(
    discovery, store, reader, child_flag
):
    store.get_items.return_value = [
        label("bank"),
        label("icici-card", is_email_notif=child_flag),
    ]
    reader.get_message_metadata.return_value = message(
        "message-1", 3000, "bank", "icici-card"
    )
    event = {"label": _BANK, "has_attachment": False}

    if child_flag is False:
        discovery.run(event)
        store.insert_email.assert_called_once()
        return
    with pytest.raises(DiscoveryError) as raised:
        discovery.run(event)
    assert raised.value.failures[0]["code"] == "invalid_label_configuration"
    store.insert_email.assert_not_called()


@pytest.mark.parametrize(
    ("other", "routes", "winner"),
    [
        ("updates", {}, None),
        ("updates", {"cards": "cards/a", "updates": "cards/b"}, None),
        ("updates", {"cards": "cards/a"}, None),
        ("updates", {"cards": "cards/a/", "updates": "cards/a"}, "cards"),
        ("bank", {"cards": "cards/a", "bank": "cards/a"}, None),
    ],
)
def test_unrelated_labels_need_one_template_and_route(
    store, reader, other, routes, winner
):
    store.get_items.return_value = [
        {**label(key), "s3_path": routes.get(key)} for key in (other, "cards")
    ]
    reader.iter_messages.side_effect = lambda *args, **kwargs: iter(
        [{"id": "message-1"}]
    )
    reader.get_message_metadata.return_value = message(
        "message-1", 3000, "cards", other
    )
    discovery = build_discovery(store, reader)

    if winner is None:
        with pytest.raises(DiscoveryError) as raised:
            discovery.run(_NOTIFICATIONS)
        assert {row["code"] for row in raised.value.failures} == {
            "conflicting_notification_labels"
        }
        store.insert_email.assert_not_called()
        store.update_fields.assert_not_called()
        return
    discovery.run(_NOTIFICATIONS)
    store.insert_email.assert_called_once()
    assert (
        store.insert_email.call_args.args[1]["selected_label"]
        == _NAMES[winner]
    )


def test_registered_messages_use_no_gmail_quota(
    discovery, store, reader, pauses
):
    reader.iter_messages.return_value = iter([{"id": "old"}, {"id": "new"}])
    reader.get_message_metadata.return_value = message("new", 2000)
    store.get_email.side_effect = lambda table, connection, message_id: (
        {"internal_date_ms": Decimal(3000)} if message_id == "old" else None
    )

    result = discovery.run(_NOTIFICATIONS)

    reader.get_message_metadata.assert_called_once_with(_CONNECTION, "new")
    reader.read_message.assert_called_once_with(
        _CONNECTION, "new", notification=True
    )
    assert result["labels"][0] == {
        "label_id": "bank",
        "registered": 1,
        "skipped": 1,
        "max_timestamp": 3000,
    }
    assert pauses.call_args_list == [call(1.6)]


@pytest.mark.parametrize(
    "request_name", ["get_message_metadata", "read_message"]
)
def test_rate_limited_request_waits_and_continues(
    discovery, store, reader, pauses, request_name
):
    request = getattr(reader, request_name)
    request.side_effect = [
        GmailReaderError("gmail_access_denied_or_rate_limited"),
        request.return_value,
    ]

    discovery.run(_NOTIFICATIONS)

    store.insert_email.assert_called_once()
    assert pauses.call_args_list == [call(60), call(1.6)]


@pytest.mark.parametrize(("remaining", "waits"), [(900_000, 3), (69_999, 0)])
def test_rate_limit_waits_are_bounded(
    discovery, store, reader, pauses, remaining, waits
):
    reader.get_message_metadata.side_effect = GmailReaderError(
        "gmail_access_denied_or_rate_limited"
    )
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: remaining)

    with pytest.raises(DiscoveryError):
        discovery.run(_NOTIFICATIONS, context)

    assert pauses.call_count == waits
    store.update_fields.assert_not_called()


def test_pdf_scan_waits_for_quota_and_skips_registered_messages(
    discovery, store, reader, pauses
):
    """An interrupted scan must resume without spending quota again."""
    reader.iter_messages.return_value = iter([{"id": "old"}, {"id": "new"}])
    reader.get_pdf_message_metadata.side_effect = [
        GmailReaderError("gmail_rate_limited"),
        message("new", 2000),
    ]
    store.get_email.side_effect = lambda table, connection, message_id: (
        {"internal_date_ms": Decimal(3000)} if message_id == "old" else None
    )

    result = discovery.run({"label": _BANK, "has_attachment": True})

    read = [c.args[1] for c in reader.get_pdf_message_metadata.call_args_list]
    assert read == ["new", "new"]
    assert result["labels"][0]["registered"] == 1
    assert result["labels"][0]["skipped"] == 1
    assert result["labels"][0]["max_timestamp"] == 3000
    assert pauses.call_args_list == [call(60), call(1.6)]


def test_unreadable_body_is_left_to_extraction(discovery, store, reader):
    reader.read_message.side_effect = GmailReaderError("invalid_message_body")

    discovery.run(_NOTIFICATIONS)

    stored = store.insert_email.call_args.args[1]
    assert stored["has_attachment"] is False
