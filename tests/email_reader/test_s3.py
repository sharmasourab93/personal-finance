"""Unit tests for private, idempotent S3 writes."""

import hashlib
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from botocore.exceptions import ClientError

from aws_mocks import aws_client
from email_reader.core.contracts import PdfValidator
from email_reader.core.errors import PdfProcessingError, StorageError
from email_reader.s3 import S3Api, s3_api

_DESTINATION = {"bucket": "private-synthetic-bucket", "key": "private/doc.pdf"}
_SECRET = "sensitive-synthetic-service-text"
_BODY = b"synthetic document bytes"


def error(code, operation="PutObject"):
    return ClientError(
        {"Error": {"Code": code, "Message": _SECRET}}, operation
    )


@pytest.fixture
def adapter(monkeypatch):
    client = aws_client("s3")
    validator = Mock(spec=PdfValidator)
    sleep = Mock()
    monkeypatch.setattr(s3_api, "time", SimpleNamespace(sleep=sleep))
    return S3Api(client, validator), client, validator, sleep


def test_json_upload_uses_canonical_bytes_hash_and_write_precondition(adapter):
    api, client, validator, _ = adapter
    metadata = {"z": [1, False, None], "a": {"z": "café", "a": True}}
    expected = b'{"a":{"a":true,"z":"caf\\u00e9"},"z":[1,false,null]}'

    assert api.put_metadata(metadata, _DESTINATION) == {
        **_DESTINATION,
        "created": True,
    }
    client.put_object.assert_called_once_with(
        Bucket=_DESTINATION["bucket"],
        Key=_DESTINATION["key"],
        Body=expected,
        ContentType="application/json",
        Metadata={"sha256": hashlib.sha256(expected).hexdigest()},
        IfNoneMatch="*",
    )
    client.head_object.assert_not_called()
    validator.validate_pdf.assert_not_called()


def test_pdf_validates_before_writing_and_marks_content_readable(adapter):
    api, client, validator, _ = adapter
    order = Mock()
    order.attach_mock(validator, "validator")
    order.attach_mock(client, "client")

    assert api.put_pdf(_BODY, _DESTINATION) == {
        **_DESTINATION,
        "created": True,
    }
    assert order.mock_calls == [
        call.validator.validate_pdf(_BODY),
        call.client.put_object(
            Bucket=_DESTINATION["bucket"],
            Key=_DESTINATION["key"],
            Body=_BODY,
            ContentType="application/pdf",
            Metadata={
                "sha256": hashlib.sha256(_BODY).hexdigest(),
                "pdf-validation": "readable-unencrypted-v1",
            },
            IfNoneMatch="*",
        ),
    ]


def test_invalid_pdf_never_attempts_upload(adapter):
    api, client, validator, sleep = adapter
    failure = PdfProcessingError("invalid_pdf")
    validator.validate_pdf.side_effect = failure

    with pytest.raises(PdfProcessingError) as caught:
        api.put_pdf(_BODY, _DESTINATION)

    assert caught.value is failure
    assert client.mock_calls == []
    sleep.assert_not_called()


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        [],
        {"value": float("nan")},
        {"value": float("inf")},
        {"value": b"bytes"},
        {"a": 1, 2: "mixed"},
    ],
)
def test_invalid_json_is_rejected_before_upload(adapter, metadata):
    api, client, _, _ = adapter

    with pytest.raises(StorageError) as caught:
        api.put_metadata(metadata, _DESTINATION)

    assert caught.value.code == "invalid_metadata"
    assert client.mock_calls == []


@pytest.mark.parametrize(
    "destination",
    [
        None,
        {},
        {"bucket": "", "key": "file"},
        {"bucket": 4, "key": "file"},
        {"bucket": "bucket", "key": None},
        {"bucket": "bucket", "key": ""},
        {"bucket": "bucket", "key": "/absolute"},
        {"bucket": "bucket", "key": "file?query"},
        {"bucket": "bucket", "key": "file#fragment"},
    ],
)
def test_invalid_destination_never_reaches_sdk(adapter, destination):
    api, client, _, _ = adapter

    with pytest.raises(StorageError) as caught:
        api.put_metadata({}, destination)

    assert caught.value.code == "invalid_destination"
    assert client.mock_calls == []


@pytest.mark.parametrize("code", ["404", "NoSuchKey", "NotFound"])
def test_object_exists_only_treats_known_missing_codes_as_absence(
    adapter, code
):
    api, client, _, _ = adapter
    client.head_object.side_effect = [{}, error(code, "HeadObject")]

    assert api.object_exists(**_DESTINATION) is True
    assert api.object_exists(**_DESTINATION) is False
    assert (
        client.head_object.call_args_list
        == [call(Bucket=_DESTINATION["bucket"], Key=_DESTINATION["key"])] * 2
    )


@pytest.mark.parametrize(
    "failure", [error("AccessDenied", "HeadObject"), OSError(_SECRET)]
)
def test_object_exists_failures_are_redacted(adapter, caplog, failure):
    api, client, _, _ = adapter
    client.head_object.side_effect = failure

    with pytest.raises(StorageError) as caught:
        api.object_exists(**_DESTINATION)

    assert caught.value.code == "s3_head_failed"
    assert "s3_head_failed" in caplog.text
    assert _SECRET not in str(caught.value)
    assert _SECRET not in caplog.text
    assert _DESTINATION["key"] not in caplog.text
    assert _DESTINATION["bucket"] not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.parametrize("code", ["412", "PreconditionFailed"])
def test_preexisting_identical_pdf_is_reused_without_overwrite(adapter, code):
    api, client, validator, sleep = adapter
    client.put_object.side_effect = error(code)
    client.head_object.return_value = {
        "ContentType": "application/pdf",
        "Metadata": {
            "sha256": hashlib.sha256(_BODY).hexdigest(),
            "pdf-validation": "readable-unencrypted-v1",
            "unrelated": "allowed",
        },
    }

    assert api.put_pdf(_BODY, _DESTINATION) == {
        **_DESTINATION,
        "created": False,
    }
    validator.validate_pdf.assert_called_once_with(_BODY)
    client.put_object.assert_called_once()
    assert client.put_object.call_args.kwargs["IfNoneMatch"] == "*"
    client.head_object.assert_called_once_with(
        Bucket=_DESTINATION["bucket"], Key=_DESTINATION["key"]
    )
    sleep.assert_not_called()


@pytest.mark.parametrize(
    ("existing_source", "existing_digest", "expected"),
    [
        (
            "other-source",
            hashlib.sha256(_BODY).hexdigest(),
            "s3_object_name_conflict",
        ),
        (None, hashlib.sha256(_BODY).hexdigest(), "s3_object_name_conflict"),
        ("same-source", "different-bytes", "s3_object_conflict"),
    ],
)
def test_pdf_reuse_requires_matching_source_and_content(
    adapter, existing_source, existing_digest, expected
):
    api, client, _, _ = adapter
    client.put_object.side_effect = error("PreconditionFailed")
    stored_metadata = {
        "sha256": existing_digest,
        "pdf-validation": "readable-unencrypted-v1",
    }
    if existing_source is not None:
        stored_metadata["attachment-source"] = existing_source
    client.head_object.return_value = {
        "ContentType": "application/pdf",
        "Metadata": stored_metadata,
    }

    with pytest.raises(StorageError) as failure:
        api.put_pdf(_BODY, _DESTINATION, source_id="same-source")

    assert failure.value.code == expected
    request = client.put_object.call_args.kwargs
    assert request["Metadata"]["attachment-source"] == "same-source"
    assert request["IfNoneMatch"] == "*"
    client.put_object.assert_called_once()


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"ContentType": "application/json"}, "s3_object_conflict"),
        ({"Metadata": {"sha256": "different-bytes"}}, "s3_object_conflict"),
        (
            {"Metadata": {"sha256": hashlib.sha256(_BODY).hexdigest()}},
            "s3_object_conflict",
        ),
        ({}, "s3_existing_object_check_failed"),
    ],
)
def test_precondition_failure_requires_verified_content(
    adapter, caplog, changes, expected
):
    api, client, _, sleep = adapter
    client.put_object.side_effect = error("PreconditionFailed")
    if changes:
        client.head_object.return_value = {
            "ContentType": "application/pdf",
            "Metadata": {
                "sha256": hashlib.sha256(_BODY).hexdigest(),
                "pdf-validation": "readable-unencrypted-v1",
            },
            **changes,
        }
    else:
        client.head_object.side_effect = error("AccessDenied", "HeadObject")

    with pytest.raises(StorageError) as caught:
        api.put_pdf(_BODY, _DESTINATION)

    assert caught.value.code == expected
    client.put_object.assert_called_once()
    client.head_object.assert_called_once()
    sleep.assert_not_called()
    assert expected in caplog.text
    assert _SECRET not in str(caught.value) + caplog.text
    assert _DESTINATION["key"] not in caplog.text
    assert _DESTINATION["bucket"] not in caplog.text


def test_transient_conflicts_retry_identical_conditional_requests(
    adapter, caplog
):
    api, client, validator, sleep = adapter
    client.put_object.side_effect = [
        error("409"),
        error("ConditionalRequestConflict"),
        {},
    ]

    assert api.put_pdf(_BODY, _DESTINATION)["created"] is True

    first_call = client.put_object.call_args_list[0]
    assert client.put_object.call_args_list == [first_call] * 3
    assert sleep.call_args_list == [call(0.1), call(0.2)]
    validator.validate_pdf.assert_called_once_with(_BODY)
    client.head_object.assert_not_called()
    assert "attempt=1 max_attempts=3" in caplog.text
    assert "attempt=2 max_attempts=3" in caplog.text
    assert _SECRET not in caplog.text


def test_retry_budget_is_bounded_and_no_read_fallback_occurs_on_409(
    adapter, caplog
):
    api, client, _, sleep = adapter
    client.put_object.side_effect = error("ConditionalRequestConflict")

    with pytest.raises(StorageError) as caught:
        api.put_pdf(_BODY, _DESTINATION)

    assert caught.value.code == "s3_upload_failed"
    assert client.put_object.call_count == 3
    assert sleep.call_args_list == [call(0.1), call(0.2)]
    client.head_object.assert_not_called()
    assert "attempt=3 reason=s3_upload_failed" in caplog.text
    assert _SECRET not in str(caught.value) + caplog.text


def test_retry_can_reuse_a_matching_object_written_by_another_worker(adapter):
    api, client, _, sleep = adapter
    body = b'{"content":"synthetic"}'
    client.put_object.side_effect = [error("409"), error("412")]
    client.head_object.return_value = {
        "ContentType": "application/json",
        "Metadata": {"sha256": hashlib.sha256(body).hexdigest()},
    }

    assert (
        api.put_metadata({"content": "synthetic"}, _DESTINATION)["created"]
        is False
    )
    assert client.put_object.call_count == 2
    assert (
        client.put_object.call_args_list[0]
        == client.put_object.call_args_list[1]
    )
    sleep.assert_called_once_with(0.1)
    client.head_object.assert_called_once()


@pytest.mark.parametrize(
    "failure", [error("AccessDenied"), error("SlowDown"), OSError(_SECRET)]
)
def test_other_s3_failures_propagate_without_adapter_retry(
    adapter, caplog, failure
):
    api, client, _, sleep = adapter
    client.put_object.side_effect = failure

    with pytest.raises(StorageError) as caught:
        api.put_metadata({}, _DESTINATION)

    assert caught.value.code == "s3_upload_failed"
    client.put_object.assert_called_once()
    client.head_object.assert_not_called()
    sleep.assert_not_called()
    assert "s3_upload_failed" in caplog.text
    assert _SECRET not in str(caught.value) + caplog.text


@pytest.mark.parametrize(
    "response",
    [
        None,
        [_SECRET],
        {"ContentType": "application/pdf", "Metadata": None},
        {"ContentType": "application/pdf", "Metadata": [_SECRET]},
        {"ContentType": "application/pdf", "Metadata": _SECRET},
    ],
)
def test_malformed_head_response_fails_existing_object_check(
    adapter, caplog, response
):
    api, client, _, sleep = adapter
    client.put_object.side_effect = error("PreconditionFailed")
    client.head_object.return_value = response

    with pytest.raises(StorageError) as caught:
        api.put_pdf(_BODY, _DESTINATION)

    assert caught.value.code == "s3_existing_object_check_failed"
    assert caught.value.code in caplog.text
    assert _SECRET not in str(caught.value) + caplog.text
    assert _DESTINATION["key"] not in caplog.text
    assert _DESTINATION["bucket"] not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    client.put_object.assert_called_once()
    client.head_object.assert_called_once()
    sleep.assert_not_called()


def test_missing_head_metadata_cannot_confirm_identical_pdf(adapter):
    api, client, _, sleep = adapter
    client.put_object.side_effect = error("PreconditionFailed")
    client.head_object.return_value = {"ContentType": "application/pdf"}

    with pytest.raises(StorageError) as caught:
        api.put_pdf(_BODY, _DESTINATION)

    assert caught.value.code == "s3_object_conflict"
    client.put_object.assert_called_once()
    client.head_object.assert_called_once()
    sleep.assert_not_called()


@pytest.mark.parametrize("payload", [None, {"Error": None}])
def test_malformed_s3_error_envelopes_fail_without_retry(
    adapter, caplog, payload
):
    api, client, _, sleep = adapter
    failure = RuntimeError(_SECRET)
    failure.response = payload
    client.put_object.side_effect = failure

    with pytest.raises(StorageError) as caught:
        api.put_metadata({}, _DESTINATION)

    assert caught.value.code == "s3_upload_failed"
    assert _SECRET not in str(caught.value) + caplog.text
    client.put_object.assert_called_once()
    sleep.assert_not_called()
