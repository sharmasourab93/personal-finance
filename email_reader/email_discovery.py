"""Discover watched Gmail labels and register message metadata in DynamoDB."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from email_reader.core.errors import DiscoveryError, EmailReaderError

if TYPE_CHECKING:
    from email_reader.dynamodb import EmailReaderDynamoDBApi
    from email_reader.gmail import GmailReader

logger = logging.getLogger(__name__)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _timestamp_ms(value: Any) -> int:
    if not isinstance(value, bool):
        if isinstance(value, int):
            return value
        if (
            isinstance(value, Decimal)
            and value.is_finite()
            and value == value.to_integral_value()
        ):
            return int(value)
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                try:
                    parsed = datetime.fromisoformat(value)
                except ValueError:
                    pass
                else:
                    if parsed.utcoffset() is not None:
                        return (parsed - _EPOCH) // timedelta(milliseconds=1)
    raise EmailReaderError("invalid_message_timestamp")


class EmailDiscovery:
    """Read labels for one Gmail connection and write one item per message."""

    def __init__(
        self,
        *,
        dynamodb: EmailReaderDynamoDBApi,
        reader: GmailReader,
        labels_table: str,
        transactions_table: str,
        connection_id: str,
    ) -> None:
        if (
            any(
                not isinstance(value, str) or not value.strip()
                for value in (labels_table, transactions_table, connection_id)
            )
            or labels_table == transactions_table
        ):
            raise EmailReaderError("invalid_discovery_configuration")
        self._dynamodb = dynamodb
        self._reader = reader
        self._labels_table = labels_table
        self._transactions_table = transactions_table
        self._connection_id = connection_id

    @staticmethod
    def _check_time(context: object) -> None:
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        if callable(remaining) and remaining() < 10_000:
            raise EmailReaderError("insufficient_execution_time")

    def _message_record(
        self, message_id: str, label_id: str, label_name: str
    ) -> dict[str, Any] | None:
        try:
            message = self._reader.get_message_metadata(self._connection_id, message_id)
        except EmailReaderError as error:
            if error.code == "message_not_found":
                return None
            raise
        if message.get("id") != message_id:
            raise EmailReaderError("message_identity_mismatch")
        label_ids = message.get("labelIds", [])
        if not isinstance(label_ids, list) or not all(
            isinstance(value, str) and value for value in label_ids
        ):
            raise EmailReaderError("invalid_gmail_response")
        if label_id not in label_ids:
            return None  # The label was removed after the message was listed.

        thread_id = message.get("threadId")
        history_id = message.get("historyId")
        size = message.get("sizeEstimate")
        if (
            not isinstance(thread_id, str)
            or not thread_id
            or not isinstance(history_id, str)
            or not history_id
            or (size is not None and (type(size) is not int or size < 0))
        ):
            raise EmailReaderError("invalid_gmail_response")
        timestamp = _timestamp_ms(message.get("internalDate"))
        try:
            received = _EPOCH + timedelta(milliseconds=timestamp)
            received_at_utc = received.isoformat(timespec="milliseconds")
            received_at_local = received.astimezone().isoformat(timespec="milliseconds")
        except (OverflowError, OSError, ValueError):
            raise EmailReaderError("invalid_message_timestamp") from None

        payload = message.get("payload", {})
        if not isinstance(payload, Mapping):
            raise EmailReaderError("invalid_gmail_response")
        raw_headers = payload.get("headers", [])
        if not isinstance(raw_headers, list):
            raise EmailReaderError("invalid_gmail_response")
        headers = {}
        for header in raw_headers:
            if (
                not isinstance(header, Mapping)
                or not isinstance(header.get("name"), str)
                or not isinstance(header.get("value"), str)
            ):
                raise EmailReaderError("invalid_gmail_response")
            headers[header["name"].lower()] = header["value"]

        return {
            "connection_id": self._connection_id,
            "message_id": message_id,
            "provider": "gmail",
            "label_id": label_id,
            "selected_label": label_name,
            "label_ids": label_ids,
            "thread_id": thread_id,
            "gmail_history_id": history_id,
            "internal_date_ms": timestamp,
            "received_at": received_at_utc,
            "received_at_utc": received_at_utc,
            "received_at_local": received_at_local,
            "estimated_size_bytes": size,
            "is_read": "UNREAD" not in label_ids,
            "sender": headers.get("from", ""),
            "recipient": headers.get("to", ""),
            "subject": headers.get("subject", ""),
            "header_date": headers.get("date", ""),
            "rfc_message_id": headers.get("message-id", ""),
        }

    def _discover_label(
        self, row: Mapping[str, Any], context: object
    ) -> dict[str, Any]:
        label_id = row.get("label_id")
        label_name = row.get("Label_Name")
        processed = row.get("Processed", False)
        saved_timestamp = row.get("max_timestamp")
        if (
            not isinstance(label_id, str)
            or not label_id.strip()
            or not isinstance(label_name, str)
            or not label_name.strip()
            or not isinstance(processed, bool)
            or ("max_timestamp" in row and saved_timestamp is None)
        ):
            raise EmailReaderError("invalid_label_configuration")

        saved_ms = (
            _timestamp_ms(saved_timestamp) if saved_timestamp is not None else None
        )
        cutoff = saved_ms if processed and saved_ms != 0 else None
        # Gmail search uses seconds. Include the boundary second, then compare
        # exact milliseconds below. A message with the same ms can have a new ID.
        query = (
            f"after:{cutoff // 1000 - 1}"
            if cutoff is not None and cutoff >= 1000
            else None
        )
        latest = cutoff
        registered = skipped = 0
        for reference in self._reader.iter_messages(
            self._connection_id,
            label_id,
            query=query,
            check_time=lambda: self._check_time(context),
        ):
            self._check_time(context)
            record = self._message_record(reference["id"], label_id, label_name)
            if record is None or (
                cutoff is not None and record["internal_date_ms"] < cutoff
            ):
                skipped += 1
                continue
            self._check_time(context)
            record["processed_timestamp"] = datetime.now(timezone.utc).isoformat(
                timespec="milliseconds"
            )
            created = self._dynamodb.insert_email(self._transactions_table, record)
            if created:
                registered += 1
            else:
                skipped += 1
            timestamp = record["internal_date_ms"]
            latest = timestamp if latest is None else max(latest, timestamp)

        self._check_time(context)
        fields: dict[str, Any] = {"Processed": True}
        if latest is not None:
            fields["max_timestamp"] = latest
        elif saved_ms is not None:
            fields["max_timestamp"] = 0  # Clear the cutoff after an empty backfill.
        if not processed or latest != cutoff:
            self._dynamodb.update_fields(
                self._labels_table,
                {"connection_id": self._connection_id, "label_id": label_id},
                fields,
                conditions={
                    "Label_Name": label_name,
                    "Processed": row.get("Processed"),
                    "max_timestamp": saved_timestamp,
                },
            )
        return {
            "label_id": label_id,
            "registered": registered,
            "skipped": skipped,
            "max_timestamp": latest,
        }

    def run(self, event: Mapping[str, Any], context: object = None) -> dict[str, Any]:
        """Process the configured connection's labels, optionally narrowed to one name."""
        if (
            event.get("connection_id", self._connection_id) != self._connection_id
            or "connection_ids" in event
            or "labels" in event
        ):
            raise EmailReaderError("invalid_discovery_selection")
        selected = event.get("label")
        if "label" in event and (not isinstance(selected, str) or not selected.strip()):
            raise EmailReaderError("invalid_discovery_selection")

        self._check_time(context)
        rows = [
            row
            for row in self._dynamodb.get_items(self._labels_table)
            if row.get("connection_id") == self._connection_id
            and (selected is None or row.get("Label_Name") == selected)
        ]
        if selected is not None and not rows:
            raise EmailReaderError("label_not_configured")

        results: list[dict[str, Any]] = []
        failures: list[dict[str, str]] = []
        for row in rows:
            try:
                self._check_time(context)
                results.append(self._discover_label(row, context))
            except EmailReaderError as error:
                label_id = row.get("label_id")
                failures.append(
                    {
                        "connection_id": self._connection_id,
                        "label_id": label_id if isinstance(label_id, str) else "",
                        "code": error.code,
                    }
                )
                logger.error("Email discovery failed [reason=%s]", error.code)
        if failures:
            raise DiscoveryError(failures)
        return {
            "status": "COMPLETED",
            "connection_id": self._connection_id,
            "labels": results,
        }
