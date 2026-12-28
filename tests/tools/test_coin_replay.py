from datetime import date
from unittest.mock import Mock

import pytest
from email_reader.core.errors import DynamoDBConditionFailedError
from email_reader.dynamodb.email_reader_dynamodb_api import (
    EmailReaderDynamoDBApi,
)

from tools import replay_coin


def test_preview_and_apply_filter_scope_and_protect_reused_registrations(
    monkeypatch,
):
    db = Mock()
    queue = Mock()
    row = dict(
        message_id="a",
        thread_id="x",
        selected_label="test",
        sender="test" + chr(64) + "qmailer.zerodha.net",
        subject="Coin by Zerodha - Allotment report - 01-01-2026",
        received_at_local="2026-01-03T01:00:00+05:30",
        received_at_utc="2026-01-02T19:30:00Z",
        extraction_status="EXCLUDED",
        processing_type="NOTIFICATION",
        has_attachment=False,
    )
    db.registrations_for_label.return_value = [
        row,
        dict(row, message_id="b", extraction_status="NO_PDF"),
        dict(row, mail_export={}),
        dict(row, extraction_status="COMPLETED"),
        dict(row, selected_label="unrelated"),
        dict(row, extraction_objects=[{}]),
        dict(row, subject="other"),
        dict(row, has_attachment=True),
        dict(
            row,
            received_at_local="2026-01-04T01:00:00+05:30",
            received_at_utc="2026-01-03T19:30:00Z",
        ),
    ]
    opts = dict(
        table="test",
        connection="fixture",
        label="test",
        family="allotment",
        start=date(2026, 1, 3),
        end=date(2026, 1, 3),
    )
    assert replay_coin.replay(db, queue, **opts)["eligible"] == 2
    db.update_fields.assert_not_called()
    queue.send.assert_not_called()
    with pytest.raises(ValueError):
        replay_coin.replay(db, queue, **opts, apply=True)
    monkeypatch.setattr(replay_coin, "COIN_LABELS", {"test"})
    db.update_fields.side_effect = [None, DynamoDBConditionFailedError()]
    assert replay_coin.replay(db, queue, **opts, apply=True) == {
        "eligible": 2,
        "changed": 1,
        "dispatched": 1,
    }
    queue.send.assert_called_once_with(
        {"connection_id": "fixture", "message_id": "a"}
    )
    check = db.update_fields.call_args.kwargs["conditions"]
    assert (
        check["mail_export"] is None and check["extraction_status"] == "NO_PDF"
    )
    assert check["selected_label"] == "test"
    assert not any(
        "timestamp" in field for field in db.update_fields.call_args.args[2]
    )


def test_registration_projection_continues_after_empty_page():
    api = Mock()
    cursor = {"message_id": "test"}
    api.query.side_effect = [
        {"items": [], "last_evaluated_key": cursor},
        {"items": [{"id": 1}], "last_evaluated_key": None},
    ]
    assert list(
        EmailReaderDynamoDBApi(api).registrations_for_label("t", "c", "l")
    ) == [{"id": 1}]
    assert api.query.call_args.kwargs["exclusive_start_key"] == cursor


def test_interrupted_dispatch_resumes_pending_work_only(monkeypatch):
    monkeypatch.setattr(replay_coin, "COIN_LABELS", {"test"})
    row = dict(
        message_id="a",
        thread_id="x",
        selected_label="test",
        sender="test" + chr(64) + "qmailer.zerodha.net",
        subject="Coin by Zerodha - Allotment report - 01-01-2026",
        received_at_local="2026-01-03T01:00:00+05:30",
        received_at_utc="2026-01-02T19:30:00Z",
        extraction_status="NO_PDF",
        has_attachment=False,
    )
    db = Mock()
    db.registrations_for_label.return_value = [row]

    def change(table, identity, fields, *, conditions):
        assert all(row.get(k) == v for k, v in conditions.items())
        row.update(fields)

    db.update_fields.side_effect = change
    queue = Mock()
    queue.send.side_effect = [RuntimeError("test"), None]
    opts = dict(
        table="test",
        connection="test",
        label="test",
        family="allotment",
        start=date(2026, 1, 3),
        end=date(2026, 1, 3),
        apply=True,
    )
    with pytest.raises(RuntimeError):
        replay_coin.replay(db, queue, **opts)
    assert row["extraction_status"] == "REPLAY_PENDING"
    assert replay_coin.replay(db, queue, **opts)["dispatched"] == 1
    row["mail_export"] = {}
    assert replay_coin.replay(db, queue, **opts)["eligible"] == 0
    assert queue.send.call_count == 2
