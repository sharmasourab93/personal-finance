"""Send and decode SQS extraction tasks containing registered email keys."""

import json
from collections.abc import Mapping
from typing import Any

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import EmailIdentity

_EVENT_TYPE = "EMAIL_EXTRACTION"
_IDENTITY_KEYS = ("connection_id", "message_id")
_RETRY_SECONDS = 120


class ExtractionQueue:
    """Publish one extraction task to the configured SQS work queue."""

    def __init__(self, client: Any, url: str) -> None:
        """Bind the publisher to the work queue URL."""
        self._client = client
        self._url = url

    def send(self, identity: EmailIdentity) -> None:
        """Leave the stream record retryable if SQS does not accept the task."""
        try:
            self._client.send_message(
                QueueUrl=self._url,
                MessageBody=json.dumps(
                    {"event_type": _EVENT_TYPE, **identity},
                    separators=(",", ":"),
                ),
            )
        except Exception:
            raise EmailReaderError("extraction_task_enqueue_failed") from None

    def retry_soon(self, receipt_handle: object) -> bool:
        """Make a failed task visible again before the queue's own timeout.

        Return False if SQS keeps the longer timeout. The task is still
        retried, only later.
        """
        if not isinstance(receipt_handle, str) or not receipt_handle:
            return False
        try:
            self._client.change_message_visibility(
                QueueUrl=self._url,
                ReceiptHandle=receipt_handle,
                VisibilityTimeout=_RETRY_SECONDS,
            )
        except Exception:
            return False
        return True


def read_extraction_task(
    record: Mapping[str, Any], queue_arn: str
) -> EmailIdentity:
    """Accept work only from the extraction queue and validate its keys."""
    if (
        record.get("eventSource") != "aws:sqs"
        or record.get("eventSourceARN") != queue_arn
    ):
        raise EmailReaderError("unexpected_extraction_queue_source")

    body = record.get("body")
    if not isinstance(body, str):
        raise EmailReaderError("invalid_extraction_task")
    try:
        identity = json.loads(body)
    except ValueError, RecursionError:
        raise EmailReaderError("invalid_extraction_task") from None
    if not isinstance(identity, dict) or any(
        not isinstance(identity.get(key), str) or not identity[key].strip()
        for key in _IDENTITY_KEYS
    ):
        raise EmailReaderError("invalid_extraction_task")
    # Tasks queued by earlier versions carry only the identity.
    if identity.get("event_type", _EVENT_TYPE) != _EVENT_TYPE:
        raise EmailReaderError("invalid_extraction_task")
    return {
        "connection_id": identity["connection_id"],
        "message_id": identity["message_id"],
    }
