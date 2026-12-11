"""Test DynamoDB Streams source and key validation."""

import pytest

from email_reader.core.errors import EmailReaderError
from email_reader.dynamodb.stream import transaction_insert


def test_insert_reads_keys_only(stream_arn, stream_record):
    record = stream_record(message_id=" message ")
    record["dynamodb"]["NewImage"] = {
        "message_id": {"S": "ignore-image-identity"},
    }

    assert transaction_insert(record, stream_arn) == {
        "connection_id": "synthetic-connection",
        "message_id": " message ",
    }


@pytest.mark.parametrize("event_name", ["MODIFY", "REMOVE"])
def test_updates_and_removals_do_not_require_keys(
    stream_arn, stream_record, event_name
):
    record = stream_record(event_name)
    record.pop("dynamodb")

    assert transaction_insert(record, stream_arn) is None


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("eventSource", "aws:s3", "unexpected_stream_source"),
        ("eventSourceARN", "another-stream", "unexpected_stream_source"),
        ("eventName", "OTHER", "invalid_stream_record"),
        ("eventName", None, "invalid_stream_record"),
        ("dynamodb", None, "invalid_stream_record"),
        ("dynamodb", {}, "invalid_stream_record"),
        ("dynamodb", {"Keys": []}, "invalid_stream_record"),
    ],
)
def test_rejects_bad_stream_envelopes(
    stream_arn, stream_record, field, value, reason
):
    record = stream_record()
    record[field] = value

    with pytest.raises(EmailReaderError) as failure:
        transaction_insert(record, stream_arn)

    assert failure.value.code == reason


@pytest.mark.parametrize(
    "attribute", [None, {}, {"N": "1"}, {"S": 1}, {"S": " "}]
)
@pytest.mark.parametrize("field", ["connection_id", "message_id"])
def test_rejects_missing_and_non_string_keys(
    stream_arn, stream_record, field, attribute
):
    record = stream_record()
    record["dynamodb"]["Keys"][field] = attribute

    with pytest.raises(EmailReaderError) as failure:
        transaction_insert(record, stream_arn)

    assert failure.value.code == "invalid_stream_record"
