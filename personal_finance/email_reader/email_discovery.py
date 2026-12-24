"""Register message metadata and advance each watched label's checkpoint."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from typing import Any, Protocol

from email_reader.core.errors import DiscoveryError, EmailReaderError

logger = logging.getLogger(__name__)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MIN_REMAINING_TIME_MS = 10_000


def _log_discovery_failure(
    stage: str, error: Exception, *, label_index: int | None = None
) -> None:
    """Log the failing step without logging mailbox data or exception text."""
    reason = (
        error.code
        if isinstance(error, EmailReaderError)
        else type(error).__name__
    )
    logger.error(
        "Email discovery failed [stage=%s, label_index=%s, reason=%s]",
        stage,
        label_index,
        reason,
        extra={
            "event": "stage_failed",
            "stage": stage,
            "label_index": label_index,
            "reason": reason,
        },
    )


class _DiscoveryReader(Protocol):
    """Supply message references and metadata for one watched label."""

    def iter_messages(
        self,
        connection_id: str,
        label_id: str,
        *,
        query: str | None,
        check_time: Callable[[], None],
        attachments_only: bool = False,
    ) -> Iterable[Mapping[str, Any]]:
        """Yield matching references across all pages."""
        ...

    def get_message_metadata(
        self, connection_id: str, message_id: str
    ) -> Mapping[str, Any]:
        """Fetch the fields used by the discovery record projection."""
        ...

    def get_pdf_message_metadata(
        self,
        connection_id: str,
        message_id: str,
        label_id: str,
        *,
        check_time: Callable[[], None],
    ) -> Mapping[str, Any] | None:
        """Fetch discovery metadata if the message has a PDF."""
        ...


class _DiscoveryStore(Protocol):
    """Provide the persistence operations needed to register a label scan."""

    def get_items(self, table_name: str) -> Iterable[Mapping[str, Any]]:
        """Read configured labels across all pages."""
        ...

    def insert_email(
        self, table_name: str, metadata: Mapping[str, Any]
    ) -> bool:
        """Return whether registration created a new record."""
        ...

    def update_fields(
        self,
        table_name: str,
        key: Mapping[str, Any],
        fields: Mapping[str, Any],
        *,
        conditions: Mapping[str, Any],
    ) -> object:
        """Update the checkpoint only if the observed label state matches."""
        ...


def _timestamp_ms(value: Any) -> int:
    """Read Unix milliseconds or an older timezone-aware ISO timestamp."""
    if isinstance(value, int) and not isinstance(value, bool):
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
            pass

        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise EmailReaderError("invalid_message_timestamp") from None
        if parsed.utcoffset() is not None:
            return (parsed - _EPOCH) // timedelta(milliseconds=1)

    raise EmailReaderError("invalid_message_timestamp")


def _received_times(timestamp: int) -> tuple[str, str]:
    """Render the same arrival in UTC and the invocation's local timezone."""
    try:
        received = _EPOCH + timedelta(milliseconds=timestamp)
        return (
            received.isoformat(timespec="milliseconds"),
            received.astimezone().isoformat(timespec="milliseconds"),
        )
    except OverflowError, OSError, ValueError:
        raise EmailReaderError("invalid_message_timestamp") from None


def _message_headers(message: Mapping[str, Any]) -> dict[str, str]:
    """Read case-insensitive headers from the provider's metadata envelope."""
    payload = message.get("payload", {})
    if not isinstance(payload, Mapping):
        raise EmailReaderError("invalid_gmail_response")
    raw_headers = payload.get("headers", [])
    if not isinstance(raw_headers, list):
        raise EmailReaderError("invalid_gmail_response")

    headers: dict[str, str] = {}
    for header in raw_headers:
        if (
            not isinstance(header, Mapping)
            or not isinstance(header.get("name"), str)
            or not isinstance(header.get("value"), str)
        ):
            raise EmailReaderError("invalid_gmail_response")
        headers[header["name"].lower()] = header["value"]
    return headers


class EmailDiscovery:
    """Coordinate label scans for one connection through injected ports."""

    def __init__(
        self,
        *,
        dynamodb: _DiscoveryStore,
        reader: _DiscoveryReader,
        labels_table: str,
        transactions_table: str,
        connection_id: str,
    ) -> None:
        """Bind a reader and store to one connection and distinct tables."""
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
        """Leave enough invocation time for a request or checkpoint write."""
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        if callable(remaining) and remaining() < _MIN_REMAINING_TIME_MS:
            raise EmailReaderError("insufficient_execution_time")

    def _message_record(
        self,
        message_id: str,
        label_id: str,
        label_name: str,
        *,
        has_attachment: bool,
        check_time: Callable[[], None],
    ) -> dict[str, Any] | None:
        """Translate one matching message into its metadata-only record."""
        try:
            if has_attachment:
                message = self._reader.get_pdf_message_metadata(
                    self._connection_id,
                    message_id,
                    label_id,
                    check_time=check_time,
                )
                if message is None:
                    return None
            else:
                message = self._reader.get_message_metadata(
                    self._connection_id, message_id
                )
        except EmailReaderError as error:
            if error.code == "message_not_found" or (
                has_attachment and error.code == "message_label_mismatch"
            ):
                return None
            raise

        # Recheck identity and label membership after listing the message.
        if message.get("id") != message_id:
            raise EmailReaderError("message_identity_mismatch")
        label_ids = message.get("labelIds", [])
        if not isinstance(label_ids, list) or not all(
            isinstance(value, str) and value for value in label_ids
        ):
            raise EmailReaderError("invalid_gmail_response")
        if label_id not in label_ids:
            return None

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
        received_at_utc, received_at_local = _received_times(timestamp)
        headers = _message_headers(message)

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
            "has_attachment": False,
            "sender": headers.get("from", ""),
            "recipient": headers.get("to", ""),
            "subject": headers.get("subject", ""),
            "header_date": headers.get("date", ""),
            "rfc_message_id": headers.get("message-id", ""),
        }

    def _discover_label(
        self,
        row: Mapping[str, Any],
        context: object,
        label_index: int,
        *,
        has_attachment: bool,
    ) -> dict[str, Any]:
        """Register all eligible messages before committing a label scan."""
        # A filtered scan cannot establish progress for messages it excluded.
        processed_field = "PdfProcessed" if has_attachment else "Processed"
        timestamp_field = (
            "pdf_max_timestamp" if has_attachment else "max_timestamp"
        )
        stage = "prepare_label"
        try:
            self._check_time(context)
            label_id = row.get("label_id")
            label_name = row.get("Label_Name")
            processed = row.get(processed_field, False)
            saved_timestamp = row.get(timestamp_field)
            if (
                not isinstance(label_id, str)
                or not label_id.strip()
                or not isinstance(label_name, str)
                or not label_name.strip()
                or not isinstance(processed, bool)
                or (timestamp_field in row and saved_timestamp is None)
            ):
                raise EmailReaderError("invalid_label_configuration")

            saved_ms = (
                _timestamp_ms(saved_timestamp)
                if saved_timestamp is not None
                else None
            )
            cutoff = saved_ms if processed and saved_ms != 0 else None
            # Include the boundary second in Gmail search, then compare exact
            # milliseconds below. The same timestamp can contain new messages.
            query = (
                f"after:{cutoff // 1000 - 1}"
                if cutoff is not None and cutoff >= 1000
                else None
            )

            # Duplicate inserts still count toward the timestamp checkpoint.
            latest = cutoff
            registered = skipped = 0
            stage = "list_messages"
            check_time = partial(self._check_time, context)
            filters = {"attachments_only": True} if has_attachment else {}
            for reference in self._reader.iter_messages(
                self._connection_id,
                label_id,
                query=query,
                check_time=check_time,
                **filters,
            ):
                stage = "read_message_metadata"
                self._check_time(context)
                record = self._message_record(
                    reference["id"],
                    label_id,
                    label_name,
                    has_attachment=has_attachment,
                    check_time=check_time,
                )
                if record is None or (
                    cutoff is not None and record["internal_date_ms"] < cutoff
                ):
                    skipped += 1
                else:
                    stage = "register_email"
                    self._check_time(context)
                    record["processed_timestamp"] = datetime.now(
                        timezone.utc
                    ).isoformat(timespec="milliseconds")
                    created = self._dynamodb.insert_email(
                        self._transactions_table, record
                    )
                    if created:
                        registered += 1
                    else:
                        skipped += 1
                    timestamp = record["internal_date_ms"]
                    latest = (
                        timestamp if latest is None else max(latest, timestamp)
                    )
                stage = "list_messages"

            # A concurrent label change invalidates the checkpoint write.
            stage = "update_checkpoint"
            self._check_time(context)
            fields: dict[str, Any] = {processed_field: True}
            if latest is not None:
                fields[timestamp_field] = latest
            elif saved_ms is not None:
                fields[timestamp_field] = (
                    0  # Clear the cutoff after an empty backfill.
                )
            checkpoint_updated = not processed or latest != cutoff
            if checkpoint_updated:
                self._dynamodb.update_fields(
                    self._labels_table,
                    {
                        "connection_id": self._connection_id,
                        "label_id": label_id,
                    },
                    fields,
                    conditions={
                        "Label_Name": label_name,
                        processed_field: row.get(processed_field),
                        timestamp_field: saved_timestamp,
                    },
                )
        except Exception as error:
            _log_discovery_failure(stage, error, label_index=label_index)
            raise

        logger.info(
            "Email discovery label completed [label_index=%s, registered=%s, "
            "skipped=%s, checkpoint_updated=%s]",
            label_index,
            registered,
            skipped,
            checkpoint_updated,
            extra={
                "event": "discovery_label_completed",
                "label_index": label_index,
                "registered": registered,
                "skipped": skipped,
                "checkpoint_updated": checkpoint_updated,
            },
        )
        return {
            "label_id": label_id,
            "registered": registered,
            "skipped": skipped,
            "max_timestamp": latest,
        }

    def run(
        self, event: Mapping[str, Any], context: object = None
    ) -> dict[str, Any]:
        """Scan the connection's watched labels or one requested label."""
        selected = event.get("label")
        has_attachment = event.get("has_attachment", False)
        if (
            event.get("connection_id", self._connection_id)
            != self._connection_id
            or "connection_ids" in event
            or "labels" in event
            or not isinstance(has_attachment, bool)
            or (
                "label" in event
                and (not isinstance(selected, str) or not selected.strip())
            )
        ):
            error = EmailReaderError("invalid_discovery_selection")
            _log_discovery_failure("validate_selection", error)
            raise error

        try:
            self._check_time(context)
            rows = [
                row
                for row in self._dynamodb.get_items(self._labels_table)
                if row.get("connection_id") == self._connection_id
                and (selected is None or row.get("Label_Name") == selected)
            ]
            if selected is not None and not rows:
                raise EmailReaderError("label_not_configured")
        except Exception as error:
            _log_discovery_failure("load_labels", error)
            raise

        logger.info(
            "Email discovery started [labels=%s]",
            len(rows),
            extra={"event": "discovery_started", "labels": len(rows)},
        )

        # Keep each label's failure local so the other scans can complete.
        results: list[dict[str, Any]] = []
        failures: list[dict[str, str]] = []
        for label_index, row in enumerate(rows, start=1):
            try:
                results.append(
                    self._discover_label(
                        row,
                        context,
                        label_index,
                        has_attachment=has_attachment,
                    )
                )
            except EmailReaderError as error:
                label_id = row.get("label_id")
                failures.append(
                    {
                        "connection_id": self._connection_id,
                        "label_id": (
                            label_id if isinstance(label_id, str) else ""
                        ),
                        "code": error.code,
                    }
                )
        logger.log(
            logging.WARNING if failures else logging.INFO,
            "Email discovery finished [completed_labels=%s, failed_labels=%s]",
            len(results),
            len(failures),
            extra={
                "event": "discovery_finished",
                "completed_labels": len(results),
                "failed_labels": len(failures),
            },
        )
        if failures:
            raise DiscoveryError(failures)
        return {
            "status": "COMPLETED",
            "connection_id": self._connection_id,
            "labels": results,
        }
