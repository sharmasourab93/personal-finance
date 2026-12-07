"""Decode the primary key of an insert from the configured transaction stream."""

from collections.abc import Mapping
from typing import Any

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import EmailIdentity


def transaction_insert(
    record: Mapping[str, Any], stream_arn: str
) -> EmailIdentity | None:
    if (
        record.get("eventSource") != "aws:dynamodb"
        or record.get("eventSourceARN") != stream_arn
    ):
        raise EmailReaderError("unexpected_stream_source")
    if record.get("eventName") in ("MODIFY", "REMOVE"):
        return None
    data = record.get("dynamodb")
    keys = data.get("Keys") if isinstance(data, Mapping) else None
    if record.get("eventName") != "INSERT" or not isinstance(keys, Mapping):
        raise EmailReaderError("invalid_stream_record")

    def string_key(name: str) -> str:
        attribute = keys.get(name)
        value = attribute.get("S") if isinstance(attribute, Mapping) else None
        if not isinstance(value, str) or not value.strip():
            raise EmailReaderError("invalid_stream_record")
        return value

    return {
        "connection_id": string_key("connection_id"),
        "message_id": string_key("message_id"),
    }
