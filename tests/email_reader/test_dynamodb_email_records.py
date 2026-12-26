"""Tests for DynamoDB email records, checkpoints, and extraction state."""

from decimal import Decimal
from unittest.mock import Mock, call

import pytest
from boto3.dynamodb.types import Binary

from email_reader.core.errors import (
    DynamoDBConditionFailedError,
    DynamoDBError,
    EmailReaderError,
)
from email_reader.core.models import ExtractionRegistration, ExtractionResult
from email_reader.dynamodb import DynamoDBApi, EmailReaderDynamoDBApi
from email_reader.dynamodb.extraction_repository import (
    DynamoDBExtractionRepository,
)

_TABLE = "SyntheticEmails"
_IDENTITY = {"connection_id": "connection", "message_id": "message"}
_LABEL_KEY = {"connection_id": "connection", "label_id": "label"}
_DESTINATION = {"bucket": "synthetic-bucket", "key": "out/statement.pdf"}


@pytest.fixture
def email_db():
    low_level = Mock(spec=DynamoDBApi)
    return EmailReaderDynamoDBApi(low_level), low_level


@pytest.fixture
def repository():
    email_db = Mock(spec=EmailReaderDynamoDBApi)
    return DynamoDBExtractionRepository(email_db, _TABLE, "gmail"), email_db


def page(items=(), cursor=None):
    return {"items": list(items), "last_evaluated_key": cursor}


def test_get_items_follows_cursor_across_empty_and_nonempty_pages(email_db):
    api, backing = email_db
    first_cursor = {"pk": "one"}
    second_cursor = {"pk": "two"}
    backing.scan.side_effect = [
        page(cursor=first_cursor),
        page([{"status": "registered"}], second_cursor),
        page([{"status": "ready"}]),
    ]

    assert api.get_items(_TABLE) == [
        {"status": "registered"},
        {"status": "ready"},
    ]
    assert backing.scan.call_args_list == [
        call(
            _TABLE,
            projection_expression=None,
            expression_attribute_names=None,
            exclusive_start_key=key,
        )
        for key in (None, first_cursor, second_cursor)
    ]


def test_max_timestamp_compares_timezones_and_fractional_unix_milliseconds(
    email_db,
):
    api, backing = email_db
    winner = "1970-01-01T01:00:01.000751+01:00"
    cursor = {"pk": "two"}
    backing.scan.side_effect = [
        page([{}, {"time": None}, {"time": Decimal("1000.75")}], cursor),
        page([{"time": winner}, {"time": "1970-01-01T00:00:01.000750Z"}]),
    ]

    assert api.get_max_timestamp(_TABLE, "time") == winner
    assert backing.scan.call_args_list == [
        call(
            _TABLE,
            projection_expression="#timestamp",
            expression_attribute_names={"#timestamp": "time"},
            exclusive_start_key=key,
        )
        for key in (None, cursor)
    ]


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([], None),
        ([{}, {"time": None}], None),
        ([{"time": -2}, {"time": Decimal("-1.5")}], Decimal("-1.5")),
        ([{"time": 1000}, {"time": "1970-01-01T00:00:01Z"}], 1000),
    ],
)
def test_max_timestamp_preserves_original_representation_and_first_tie(
    email_db, items, expected
):
    api, backing = email_db
    backing.scan.return_value = page(items)

    result = api.get_max_timestamp(_TABLE, "time")

    assert result == expected
    assert type(result) is type(expected)


@pytest.mark.parametrize(
    "invalid",
    [
        True,
        12.5,
        Decimal("NaN"),
        Decimal("Infinity"),
        [],
        "1970-01-01T00:00:00",
        "sensitive-invalid-time",
    ],
)
def test_max_timestamp_fails_on_bad_stored_values(email_db, invalid):
    api, backing = email_db
    backing.scan.return_value = page([{"time": invalid}])

    with pytest.raises(DynamoDBError) as caught:
        api.get_max_timestamp(_TABLE, "time")

    assert caught.value.code == "dynamodb_invalid_timestamp"
    assert "sensitive-invalid-time" not in str(caught.value)


def test_max_timestamp_rejects_empty_field_before_scanning(email_db):
    api, backing = email_db

    with pytest.raises(DynamoDBError) as caught:
        api.get_max_timestamp(_TABLE, " ")

    assert caught.value.code == "dynamodb_invalid_request"
    backing.scan.assert_not_called()


def test_update_fields_builds_existence_and_expected_value_guards(email_db):
    api, backing = email_db
    backing.update_item.return_value = {"original": "unchanged"}

    assert api.update_fields(
        _TABLE,
        _IDENTITY,
        {"Reserved Word": "value", "optional": None},
        conditions={"old_status": "waiting", "missing": None},
    ) == {"original": "unchanged"}
    backing.update_item.assert_called_once_with(
        _TABLE,
        _IDENTITY,
        "SET #field0 = :value0, #field1 = :value1",
        condition_expression=(
            "attribute_exists(#item_key) AND #check0 = :expected0 "
            "AND attribute_not_exists(#check1)"
        ),
        expression_attribute_names={
            "#item_key": "connection_id",
            "#field0": "Reserved Word",
            "#field1": "optional",
            "#check0": "old_status",
            "#check1": "missing",
        },
        expression_attribute_values={
            ":value0": "value",
            ":value1": None,
            ":expected0": "waiting",
        },
    )


@pytest.mark.parametrize(
    ("key", "fields", "conditions"),
    [
        ({}, {"field": True}, None),
        (None, {"field": True}, None),
        (_IDENTITY, {}, None),
        (_IDENTITY, [], None),
        (_IDENTITY, {"message_id": "replacement"}, None),
        (_IDENTITY, {"": "invalid"}, None),
        (_IDENTITY, {"field": True}, []),
        (_IDENTITY, {"field": True}, {" ": None}),
    ],
)
def test_invalid_update_fields_is_rejected_before_sdk(
    email_db, key, fields, conditions
):
    api, backing = email_db

    with pytest.raises(DynamoDBError) as caught:
        api.update_fields(_TABLE, key, fields, conditions=conditions)

    assert caught.value.code == "dynamodb_invalid_request"
    backing.update_item.assert_not_called()


@pytest.mark.parametrize(
    ("expected", "condition", "expected_placeholder"),
    [
        (None, "attribute_not_exists(#check0)", {}),
        ("cursor-1", "#check0 = :expected0", {":expected0": "cursor-1"}),
    ],
)
def test_label_checkpoint_uses_cas_and_marks_label_processed(
    email_db, expected, condition, expected_placeholder
):
    api, backing = email_db

    api.save_label_checkpoint(
        _TABLE,
        "connection",
        "label",
        "cursor-2",
        expected_history_id=expected,
    )

    backing.update_item.assert_called_once_with(
        _TABLE,
        _LABEL_KEY,
        "SET #field0 = :value0, #field1 = :value1",
        condition_expression=f"attribute_exists(#item_key) AND {condition}",
        expression_attribute_names={
            "#item_key": "connection_id",
            "#field0": "history_id",
            "#field1": "Processed",
            "#check0": "history_id",
        },
        expression_attribute_values={
            ":value0": "cursor-2",
            ":value1": True,
            **expected_placeholder,
        },
    )


def test_checkpoint_condition_failure_propagates_for_retry(email_db):
    api, backing = email_db
    failure = DynamoDBConditionFailedError()
    backing.update_item.side_effect = failure

    with pytest.raises(DynamoDBConditionFailedError) as caught:
        api.save_label_checkpoint(
            _TABLE,
            "connection",
            "label",
            "cursor",
            expected_history_id="stale",
        )

    assert caught.value is failure


@pytest.mark.parametrize(("history", "expected"), [("", None), ("new", " ")])
def test_blank_checkpoint_inputs_are_rejected(email_db, history, expected):
    api, backing = email_db

    with pytest.raises(DynamoDBError) as caught:
        api.save_label_checkpoint(
            _TABLE,
            "connection",
            "label",
            history,
            expected_history_id=expected,
        )

    assert caught.value.code == "dynamodb_invalid_request"
    backing.update_item.assert_not_called()


def test_get_label_and_email_use_distinct_composite_keys(email_db):
    api, backing = email_db
    backing.get_item.side_effect = [None, {"present": True}]

    assert api.get_label(_TABLE, "connection", "label") is None
    assert api.get_email(_TABLE, "connection", "message") == {"present": True}
    assert backing.get_item.call_args_list == [
        call(_TABLE, _LABEL_KEY),
        call(_TABLE, _IDENTITY),
    ]


@pytest.mark.parametrize("duplicate", [False, True])
def test_insert_label_and_email_are_conditional_and_report_duplicates(
    email_db, duplicate
):
    api, backing = email_db
    if duplicate:
        backing.put_item.side_effect = DynamoDBConditionFailedError()
    label = {**_LABEL_KEY, "Label_Name": "Synthetic Label", "Processed": False}
    email = {**_IDENTITY, "subject": "Synthetic subject"}

    assert (
        api.insert_label(_TABLE, "connection", "label", "Synthetic Label")
        is not duplicate
    )
    assert api.insert_email(_TABLE, email) is not duplicate
    assert backing.put_item.call_args_list == [
        call(
            _TABLE,
            item,
            condition_expression="attribute_not_exists(#item_key)",
            expression_attribute_names={"#item_key": "connection_id"},
        )
        for item in (label, email)
    ]


def test_nonconditional_put_failure_is_not_a_duplicate(email_db):
    api, backing = email_db
    failure = DynamoDBError("dynamodb_throttled")
    backing.put_item.side_effect = failure

    with pytest.raises(DynamoDBError) as caught:
        api.insert_email(_TABLE, _IDENTITY)

    assert caught.value is failure


@pytest.mark.parametrize(
    ("method", "args", "kwargs"),
    [
        ("get_label", (_TABLE, "", "label"), {}),
        ("get_email", (_TABLE, "connection", ""), {}),
        ("insert_label", (_TABLE, "connection", "label", ""), {}),
        ("insert_email", (_TABLE, []), {}),
        ("insert_email", (_TABLE, {"message_id": "id"}), {}),
        ("insert_email", (_TABLE, {"connection_id": "id"}), {}),
        ("insert_record", (_TABLE, {}), {"partition_key": "pk"}),
        ("insert_record", (_TABLE, {"pk": True}), {"partition_key": ""}),
    ],
)
def test_invalid_record_identity_never_calls_adapter(
    email_db, method, args, kwargs
):
    api, backing = email_db

    with pytest.raises(DynamoDBError) as caught:
        getattr(api, method)(*args, **kwargs)

    assert caught.value.code == "dynamodb_invalid_request"
    assert backing.mock_calls == []


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (None, None),
        ({}, ExtractionRegistration("gmail", None, None)),
        (
            {
                "provider": "custom",
                "selected_label": "label",
                "extraction_status": "FAILED",
            },
            ExtractionRegistration("custom", "label", "FAILED"),
        ),
        (
            {
                "provider": 7,
                "selected_label": "",
                "extraction_status": "COMPLETED",
            },
            ExtractionRegistration(None, None, "COMPLETED"),
        ),
        (
            {"provider": None, "selected_label": 7},
            ExtractionRegistration(None, None, None),
        ),
    ],
)
def test_load_maps_old_and_new_registration_rows(repository, row, expected):
    repo, backing = repository
    backing.get_email.return_value = row

    assert repo.load(_IDENTITY) == expected
    backing.get_email.assert_called_once_with(_TABLE, **_IDENTITY)


def test_repository_rejects_invalid_table_and_status(repository):
    repo, backing = repository
    backing.get_email.return_value = {"extraction_status": 42}

    with pytest.raises(EmailReaderError) as bad_status:
        repo.load(_IDENTITY)
    with pytest.raises(EmailReaderError) as bad_table:
        DynamoDBExtractionRepository(backing, "", "gmail")

    assert bad_status.value.code == "invalid_extraction_status"
    assert bad_table.value.code == "invalid_extraction_configuration"


@pytest.mark.parametrize(
    "reservation",
    [
        "invalid",
        {"processed_at": "2026-12-01T00:00:00Z"},
        {"processed_at": "", "destination": {"bucket": "ok", "key": "ok"}},
        {
            "processed_at": "present",
            "destination": {"bucket": "", "key": "ok"},
        },
        {"processed_at": "present", "destination": {"bucket": "ok", "key": 3}},
    ],
)
def test_incomplete_mail_reservation_is_rejected_without_writes(
    repository, reservation
):
    repo, backing = repository
    backing.get_email.return_value = {"mail_export": reservation}

    with pytest.raises(EmailReaderError, match="invalid_mail_export"):
        repo.load(_IDENTITY)

    backing.update_fields.assert_not_called()


@pytest.mark.parametrize(
    ("documents", "error", "status", "previous", "has_attachment", "extra"),
    [
        ((), None, "NO_PDF", None, False, {"has_attachment": False}),
        ((), None, "NO_PDF", None, True, {"has_attachment": True}),
        (
            (_DESTINATION,),
            None,
            "COMPLETED",
            "FAILED",
            True,
            {"has_attachment": True},
        ),
        (
            (_DESTINATION,),
            "pdf_password_invalid",
            "FAILED",
            None,
            True,
            {"has_attachment": True},
        ),
        ((), "message_not_found", "FAILED", "FAILED", None, {}),
    ],
)
def test_save_records_outcome_partial_documents_and_previous_status(
    repository, documents, error, status, previous, has_attachment, extra
):
    repo, backing = repository

    repo.save(
        _IDENTITY,
        ExtractionResult(documents, error, has_attachment=has_attachment),
        expected_status=previous,
    )

    backing.update_fields.assert_called_once_with(
        _TABLE,
        _IDENTITY,
        {
            "extraction_status": status,
            "extraction_objects": list(documents),
            "extraction_error": error,
            **extra,
        },
        conditions={"extraction_status": previous},
    )


def test_save_propagates_concurrent_status_changes(repository):
    repo, backing = repository
    failure = DynamoDBConditionFailedError()
    backing.update_fields.side_effect = failure

    with pytest.raises(DynamoDBConditionFailedError) as caught:
        repo.save(_IDENTITY, ExtractionResult(()), expected_status=None)

    assert caught.value is failure


@pytest.mark.parametrize("operation", ["get_items", "get_max_timestamp"])
@pytest.mark.parametrize(
    "cursors",
    [
        ({"pk": "private-cursor"}, {"pk": "private-cursor"}),
        (
            {"pk": "private-cursor", "sk": Decimal("1.0")},
            {"pk": "different", "sk": Decimal("2")},
            {"sk": Decimal("1"), "pk": "private-cursor"},
        ),
        (
            {"pk": Binary(bytearray(b"private-cursor"))},
            {"pk": Binary(b"private-cursor")},
        ),
    ],
    ids=["same-cursor", "longer-composite-cycle", "binary-key"],
)
def test_repeated_scan_cursor_raises_before_requesting_another_page(
    email_db, caplog, operation, cursors
):
    api, backing = email_db
    backing.scan.side_effect = [page(cursor=cursor) for cursor in cursors]

    with pytest.raises(DynamoDBError) as caught:
        if operation == "get_max_timestamp":
            api.get_max_timestamp(_TABLE, "time")
        else:
            api.get_items(_TABLE)

    assert caught.value.code == "dynamodb_invalid_pagination"
    assert [
        request.kwargs["exclusive_start_key"]
        for request in backing.scan.call_args_list
    ] == [None, *cursors[:-1]]
    assert "private-cursor" not in str(caught.value) + caplog.text


def test_scan_cursor_with_unhashable_key_value_raises_safe_error(email_db):
    api, backing = email_db
    backing.scan.return_value = page(cursor={"pk": ["private-value"]})

    with pytest.raises(DynamoDBError) as caught:
        api.get_items(_TABLE)

    assert caught.value.code == "dynamodb_invalid_response"
    assert "private-value" not in str(caught.value)
    backing.scan.assert_called_once()


def test_cursor_tracking_is_scoped_to_each_scan(email_db):
    api, backing = email_db
    cursor = {"pk": "same-on-each-scan"}
    backing.scan.side_effect = [
        page(cursor=cursor),
        page([{"value": 1}]),
        page(cursor=cursor),
        page([{"value": 2}]),
    ]

    assert api.get_items(_TABLE) == [{"value": 1}]
    assert api.get_items(_TABLE) == [{"value": 2}]


def test_load_reads_the_registered_type_and_receipt(repository):
    repo, backing = repository
    details = {
        "processing_type": "NOTIFICATION",
        "thread_id": "thread",
        "received_at_utc": "2026-12-31T19:00:00.000+00:00",
        "received_at_local": "2027-01-01T00:30:00.000+05:30",
    }
    backing.get_email.return_value = {"selected_label": "label", **details}

    assert repo.load(_IDENTITY) == ExtractionRegistration(
        "gmail", "label", None, **details
    )


@pytest.mark.parametrize("processing_type", ["OTHER", "pdf", 1, [], True])
def test_load_rejects_an_unknown_processing_type(repository, processing_type):
    repo, backing = repository
    backing.get_email.return_value = {"processing_type": processing_type}

    with pytest.raises(EmailReaderError, match="invalid_processing_type"):
        repo.load(_IDENTITY)


def test_save_records_a_fixed_exclusion_reason(repository):
    repo, backing = repository

    repo.save(
        _IDENTITY,
        ExtractionResult(
            (), has_attachment=False, exclusion_reason="kyc_notice"
        ),
        expected_status="FAILED",
    )

    assert backing.update_fields.call_args.args[2] == {
        "extraction_status": "EXCLUDED",
        "extraction_objects": [],
        "extraction_error": None,
        "exclusion_reason": "kyc_notice",
        "has_attachment": False,
    }
