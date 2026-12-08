"""Read registration keys from transaction stream inserts."""

from collections.abc import Mapping
from typing import Any

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import EmailIdentity

_IGNORED_EVENTS = ("MODIFY", "REMOVE")


def transaction_insert(
    record: Mapping[str, Any], stream_arn: str
) -> EmailIdentity | None:
    """Return the email identity for an insert from the expected stream."""
    if (
        record.get("eventSource") != "aws:dynamodb"
        or record.get("eventSourceARN") != stream_arn
    ):
        raise EmailReaderError("unexpected_stream_source")
    # Status writes and deletions do not register new messages.
    event_name = record.get("eventName")
    if event_name in _IGNORED_EVENTS:
        return None
    if event_name != "INSERT":
        raise EmailReaderError("invalid_stream_record")

    data = record.get("dynamodb")
    keys = data.get("Keys") if isinstance(data, Mapping) else None
    if not isinstance(keys, Mapping):
        raise EmailReaderError("invalid_stream_record")

    return {
        "connection_id": _string_key(keys, "connection_id"),
        "message_id": _string_key(keys, "message_id"),
    }


def _string_key(keys: Mapping[str, Any], name: str) -> str:
    """Read one nonblank DynamoDB string key from the record envelope."""
    attribute = keys.get(name)
    value = attribute.get("S") if isinstance(attribute, Mapping) else None
    if not isinstance(value, str) or not value.strip():
        raise EmailReaderError("invalid_stream_record")
    return value
