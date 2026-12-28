"""Decode SQS envelopes and raw S3 notifications without accessing AWS."""

import json
from urllib.parse import unquote_plus

from book_keeper.ingestion_models import MessageReceipt, StatementRevision


class InvalidStatementMessage(ValueError):
    """An SQS or S3 record lacks a valid document identity."""


def message_receipt(message: object) -> MessageReceipt:
    if (
        not isinstance(message, dict)
        or message.get("eventSource") != "aws:sqs"
    ):
        raise InvalidStatementMessage("Expected an SQS message")
    queue_arn = message.get("eventSourceARN")
    message_id = message.get("messageId")
    if not all(
        isinstance(value, str) and value.strip()
        for value in (queue_arn, message_id)
    ):
        raise InvalidStatementMessage("Missing SQS queue ARN or message ID")
    try:
        attributes = message.get("attributes", {})
        receive_count = int(attributes.get("ApproximateReceiveCount", 1))
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise InvalidStatementMessage(
            "The SQS receive count is invalid"
        ) from None
    if receive_count < 1:
        raise InvalidStatementMessage("The SQS receive count is invalid")
    return MessageReceipt(queue_arn, message_id, receive_count)


def notification_records(body: object) -> list[object]:
    if not isinstance(body, str):
        raise InvalidStatementMessage("Expected an S3 notification body")
    try:
        notification = json.loads(body)
    except ValueError:
        raise InvalidStatementMessage("Invalid S3 notification JSON") from None
    if not isinstance(notification, dict):
        raise InvalidStatementMessage("Expected an S3 notification object")
    if (
        notification.get("Service") == "Amazon S3"
        and notification.get("Event") == "s3:TestEvent"
    ):
        return []

    records = notification.get("Records")
    if not isinstance(records, list) or not records:
        raise InvalidStatementMessage(
            "Expected an S3 notification with records"
        )

    return records


def is_archived(revision: StatementRevision) -> bool:
    """Recognize files that the Email Reader stored without a reader for them."""
    folders = revision.key.split("/")[:-1]
    return (
        folders[1:3] == ["statements", "investments"]
        and "unsupported" in folders[3:]
    )


def statement_revision(record: object) -> StatementRevision:
    """Validate one document independently from its siblings."""
    if not isinstance(record, dict) or record.get("eventSource") != "aws:s3":
        raise InvalidStatementMessage("Expected an S3 notification record")
    event_name = record.get("eventName")
    if not isinstance(event_name, str) or not event_name.startswith(
        "ObjectCreated:"
    ):
        raise InvalidStatementMessage(
            "Expected an S3 object-created notification"
        )
    try:
        s3 = record["s3"]
        bucket = s3["bucket"]["name"]
        obj = s3["object"]
        encoded_key = obj["key"]
        version_id = obj["versionId"]
    except (KeyError, TypeError):
        raise InvalidStatementMessage("Missing S3 object identity") from None
    if not all(
        isinstance(value, str) and value.strip()
        for value in (bucket, encoded_key, version_id)
    ):
        raise InvalidStatementMessage(
            "Expected a bucket, key, and object version"
        )
    try:
        key = unquote_plus(encoded_key, errors="strict")
    except UnicodeError:
        raise InvalidStatementMessage(
            "Invalid S3 object key encoding"
        ) from None
    if key.startswith("/") or "?" in key or "#" in key:
        raise InvalidStatementMessage("Invalid key for a statement URI")
    return StatementRevision(bucket, key, version_id)
