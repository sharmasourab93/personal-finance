"""Register message metadata and advance each watched label's checkpoint."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any, Protocol

from email_reader.core.errors import DiscoveryError, EmailReaderError
from email_reader.core.routing import label_path
from email_reader.file_processor.notifications import (
    notification_template,
)

if TYPE_CHECKING:
    from email_reader.core.models import EmailMessage

logger = logging.getLogger(__name__)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MIN_REMAINING_TIME_MS = 10_000
_UNAVAILABLE_MESSAGE_CODES = ("message_not_found", "message_label_mismatch")
# Codes raised for a body part, which is read only after ruling out files.
_BODY_ERROR_CODES = (
    "attachment_not_found",
    "invalid_attachment_encoding",
    "invalid_message_body",
)
# Something is wrong with one message, so the scan can go on with the next one.
_MESSAGE_ERROR_CODES = (
    "conflicting_notification_labels",
    "invalid_gmail_response",
    "invalid_message_timestamp",
    "message_identity_mismatch",
    "message_structure_too_deep",
)
# A person can label an email long after it arrived. So after the new emails of
# every label, a scan looks back this far behind each checkpoint. For older
# ones, set Processed or PdfProcessed of the label to false.
_LOOK_BACK_MS = timedelta(days=90) // timedelta(milliseconds=1)
# Looking back must not use up the time of the Lambda. An email that is never
# registered is read again in each scan.
_LOOK_BACK_RESERVE_MS = 120_000
_LIMIT_CODES = (
    "gmail_rate_limited",
    "gmail_access_denied_or_rate_limited",
    "gmail_temporarily_unavailable",
)
# Gmail allows 6,000 units a minute. Registering an alert costs about 80 and
# extracting it at the same time costs about 60, so leave room for both. PDF
# scans use the same pace, because their attachments are read meanwhile.
_SECONDS_PER_MESSAGE = 1.6
_LIMIT_WAIT_SECONDS = 60
_LIMIT_WAITS = 3
_FLAGS = ("is_pdf", "is_email_notif")


def _log_discovery_failure(
    stage: str,
    error: Exception,
    *,
    label_index: int | None = None,
    message_id: str | None = None,
) -> None:
    """Log the failing step without logging mailbox data or exception text."""
    reason = (
        error.code
        if isinstance(error, EmailReaderError)
        else type(error).__name__
    )
    logger.error(
        "Email discovery failed [stage=%s, label_index=%s, reason=%s, "
        "message_id=%s]",
        stage,
        label_index,
        reason,
        message_id,
        extra={
            "event": "stage_failed",
            "stage": stage,
            "label_index": label_index,
            "reason": reason,
            "message_id": message_id,
        },
    )


class _UnreadableEmailError(EmailReaderError):
    """The whole label was scanned, but at least one email was unreadable."""


@dataclass(slots=True)
class _Scan:
    """What one pass over a label has done so far."""

    stage: str = "prepare_label"
    registered: int = 0
    skipped: int = 0
    latest: int | None = None
    unreadable: list[EmailReaderError] = field(default_factory=list)

    def saw(self, timestamp: int) -> None:
        self.latest = max(self.latest or 0, timestamp)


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

    def read_message(
        self,
        connection_id: str,
        message_id: str,
        *,
        notification: bool = False,
    ) -> EmailMessage:
        """Describe attachments and tell inline images from real files."""
        ...


class _DiscoveryStore(Protocol):
    """Provide the persistence operations needed to register a label scan."""

    def get_items(self, table_name: str) -> Iterable[Mapping[str, Any]]:
        """Read configured labels across all pages."""
        ...

    def get_email(
        self, table_name: str, connection_id: str, message_id: str
    ) -> Mapping[str, Any] | None:
        """Read one registered message."""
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


def _is_valid_label(row: Mapping[str, Any]) -> bool:
    """Require identifiers and explicit Boolean flags without guessing."""
    return all(
        isinstance(value := row.get(name), str) and value.strip()
        for name in ("label_id", "Label_Name")
    ) and all(isinstance(row.get(name), bool) for name in _FLAGS)


def _is_eligible(row: Mapping[str, Any], *, has_attachment: bool) -> bool:
    """Match the label's flag, and its template for notifications."""
    if has_attachment:
        return row.get("is_pdf") is True
    return (
        row.get("is_email_notif") is True
        and notification_template(row.get("Label_Name")) is not None
    )


def _is_ancestor(parent: str, child: str) -> bool:
    """Compare whole path segments, so A/B is not a parent of A/BC."""
    return child.startswith(parent + "/")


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
    def _check_time(
        context: object, reserve_ms: int = _MIN_REMAINING_TIME_MS
    ) -> None:
        """Leave enough invocation time for a request or checkpoint write."""
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        if callable(remaining) and remaining() < reserve_ms:
            raise EmailReaderError("insufficient_execution_time")

    def _wins_overlap(
        self,
        label_id: str,
        message_label_ids: list[str],
        labels: Mapping[str, Mapping[str, Any]],
    ) -> bool:
        """Decide whether this label routes a message with several labels.

        A child wins over its parent. Unrelated labels must share a template
        and an S3 path, and then the first exact name wins.
        """
        present = {
            key: labels[key] for key in message_label_ids if key in labels
        }
        if not all(_is_valid_label(row) for row in present.values()):
            raise EmailReaderError("invalid_label_configuration")
        names = {
            key: row["Label_Name"]
            for key, row in present.items()
            if _is_eligible(row, has_attachment=False)
        }
        leaves = {
            key: name
            for key, name in names.items()
            if not any(_is_ancestor(name, other) for other in names.values())
        }
        if len(leaves) > 1:
            templates = [notification_template(n) for n in leaves.values()]
            if any(value is not templates[0] for value in templates):
                raise EmailReaderError("conflicting_notification_labels")
            prefixes = {
                (label_path(present[key]) or "").rstrip("/") for key in leaves
            }
            if len(prefixes) != 1 or "" in prefixes:
                raise EmailReaderError("conflicting_notification_labels")
        return label_id == min(leaves, key=lambda key: (leaves[key], key))

    @staticmethod
    def _within_limits[T](request: Callable[[], T], context: object) -> T:
        """Wait for the next quota minute when Gmail limits requests."""
        for _ in range(_LIMIT_WAITS):
            try:
                return request()
            except EmailReaderError as error:
                if error.code not in _LIMIT_CODES:
                    raise
                remaining = getattr(
                    context, "get_remaining_time_in_millis", None
                )
                needed = _LIMIT_WAIT_SECONDS * 1000 + _MIN_REMAINING_TIME_MS
                if callable(remaining) and remaining() < needed:
                    raise
                logger.warning(
                    "Waiting for Gmail request quota [seconds=%s]",
                    _LIMIT_WAIT_SECONDS,
                    extra={"event": "gmail_quota_wait"},
                )
                sleep(_LIMIT_WAIT_SECONDS)
        return request()

    def _registered_timestamp(self, message_id: str) -> int | None:
        """Find an earlier registration without using Gmail quota."""
        row = self._dynamodb.get_email(
            self._transactions_table, self._connection_id, message_id
        )
        if row is None or row.get("internal_date_ms") is None:
            return None
        return _timestamp_ms(row["internal_date_ms"])

    def _has_file(self, message_id: str) -> bool | None:
        """Observe downloadable files, or return None if one is a PDF."""
        try:
            message = self._reader.read_message(
                self._connection_id, message_id, notification=True
            )
        except EmailReaderError as error:
            # Extraction reads the body again and records its failure.
            if error.code in _BODY_ERROR_CODES:
                return False
            raise
        if any(attachment.is_pdf for attachment in message.attachments):
            return None
        return message.has_attachment

    def _message_record(
        self,
        message_id: str,
        label_id: str,
        label_name: str,
        *,
        has_attachment: bool,
        labels: Mapping[str, Mapping[str, Any]],
        check_time: Callable[[], None],
        context: object,
    ) -> dict[str, Any] | None:
        """Translate one matching message into its metadata-only record."""
        try:
            if has_attachment:
                message = self._within_limits(
                    lambda: self._reader.get_pdf_message_metadata(
                        self._connection_id,
                        message_id,
                        label_id,
                        check_time=check_time,
                    ),
                    context,
                )
                if message is None:
                    return None
            else:
                message = self._within_limits(
                    lambda: self._reader.get_message_metadata(
                        self._connection_id, message_id
                    ),
                    context,
                )
        except EmailReaderError as error:
            if error.code in _UNAVAILABLE_MESSAGE_CODES:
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
        has_file: bool | None = has_attachment
        if not has_attachment:
            if not self._wins_overlap(label_id, label_ids, labels):
                return None
            try:
                check_time()
                has_file = self._within_limits(
                    lambda: self._has_file(message_id), context
                )
            except EmailReaderError as error:
                if error.code in _UNAVAILABLE_MESSAGE_CODES:
                    return None
                raise
            if has_file is None:
                # The PDF scan registers this message.
                return None
            if has_file:
                # Register it so extraction records a visible failure.
                logger.warning(
                    "Notification has an unsupported attachment",
                    extra={"event": "notification_attachment_review"},
                )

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
            "processing_type": "PDF" if has_attachment else "NOTIFICATION",
            "has_attachment": has_file,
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
        labels: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Register all eligible messages before committing a label scan.

        A message that cannot be read is reported and does not stop the others.
        The checkpoint then stays, so the next scan tries it again.
        """
        # A filtered scan cannot establish progress for messages it excluded.
        processed_field = "PdfProcessed" if has_attachment else "Processed"
        timestamp_field = (
            "pdf_max_timestamp" if has_attachment else "max_timestamp"
        )
        scan = _Scan()
        try:
            self._check_time(context)
            label_id = row.get("label_id")
            label_name = row.get("Label_Name")
            processed = row.get(processed_field, False)
            saved_timestamp = row.get(timestamp_field)
            if (
                not _is_valid_label(row)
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
            # milliseconds below.
            query = (
                f"after:{cutoff // 1000 - 1}"
                if cutoff is not None and cutoff >= 1000
                else None
            )

            self._register_messages(
                row,
                context,
                label_index,
                scan,
                query=query,
                first_ms=cutoff or 0,
                end_ms=None,
                has_attachment=has_attachment,
                labels=labels,
                check_time=partial(self._check_time, context),
            )
            # Known emails still count toward the timestamp checkpoint.
            latest = max(
                (ms for ms in (cutoff, scan.latest) if ms is not None),
                default=None,
            )

            # A concurrent label change invalidates the checkpoint write.
            scan.stage = "update_checkpoint"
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
            _log_discovery_failure(scan.stage, error, label_index=label_index)
            raise

        logger.info(
            "Email discovery label completed [label_index=%s, registered=%s, "
            "skipped=%s, checkpoint_updated=%s]",
            label_index,
            scan.registered,
            scan.skipped,
            checkpoint_updated,
            extra={
                "event": "discovery_label_completed",
                "label_index": label_index,
                "registered": scan.registered,
                "skipped": scan.skipped,
                "checkpoint_updated": checkpoint_updated,
            },
        )
        return {
            "label_id": label_id,
            "registered": scan.registered,
            "skipped": scan.skipped,
            "max_timestamp": latest,
        }

    def _register_messages(
        self,
        row: Mapping[str, Any],
        context: object,
        label_index: int,
        scan: _Scan,
        *,
        query: str | None,
        first_ms: int,
        end_ms: int | None,
        has_attachment: bool,
        labels: Mapping[str, Mapping[str, Any]],
        check_time: Callable[[], None],
    ) -> None:
        """Register each new message of a label from first_ms until end_ms."""
        label_id, label_name = row["label_id"], row["Label_Name"]
        filters = {"attachments_only": True} if has_attachment else {}
        scan.stage = "list_messages"
        for reference in self._reader.iter_messages(
            self._connection_id,
            label_id,
            query=query,
            check_time=check_time,
            **filters,
        ):
            scan.stage = "read_message_metadata"
            check_time()
            started = monotonic()
            known = self._registered_timestamp(reference["id"])
            if known is not None:
                scan.skipped += 1
                scan.saw(known)
                scan.stage = "list_messages"
                continue
            try:
                record = self._message_record(
                    reference["id"],
                    label_id,
                    label_name,
                    has_attachment=has_attachment,
                    labels=labels,
                    check_time=check_time,
                    context=context,
                )
            except EmailReaderError as error:
                if error.code not in _MESSAGE_ERROR_CODES:
                    raise
                _log_discovery_failure(
                    scan.stage,
                    error,
                    label_index=label_index,
                    message_id=reference["id"],
                )
                scan.unreadable.append(error)
                record = None
            if (
                record is None
                or record["internal_date_ms"] < first_ms
                or (
                    end_ms is not None and record["internal_date_ms"] >= end_ms
                )
            ):
                scan.skipped += 1
            else:
                scan.stage = "register_email"
                check_time()
                record["processed_timestamp"] = datetime.now(
                    timezone.utc
                ).isoformat(timespec="milliseconds")
                created = self._dynamodb.insert_email(
                    self._transactions_table, record
                )
                if created:
                    scan.registered += 1
                else:
                    scan.skipped += 1
                scan.saw(record["internal_date_ms"])
            pause = _SECONDS_PER_MESSAGE - (monotonic() - started)
            sleep(max(0.0, pause))
            scan.stage = "list_messages"

        if scan.unreadable:
            scan.stage = "finish_label"
            raise _UnreadableEmailError(scan.unreadable[0].code)

    def _look_back(
        self,
        row: Mapping[str, Any],
        context: object,
        label_index: int,
        result: dict[str, Any] | None,
        *,
        has_attachment: bool,
        labels: Mapping[str, Mapping[str, Any]],
    ) -> bool:
        """Register emails that got their label after an earlier scan.

        Add them to the result, if there is one, and return False when the time is used up. The
        checkpoint does not change, so the next scan looks at these days again.
        An email that could not be read still fails the label.
        """
        prefix = "pdf_" if has_attachment else ""
        processed = row.get("PdfProcessed" if prefix else "Processed", False)
        saved = row.get(f"{prefix}max_timestamp")
        end_ms = _timestamp_ms(saved) if processed and saved is not None else 0
        if end_ms == 0:
            # The scan has just read the whole label.
            return True
        first_ms = max(0, end_ms - _LOOK_BACK_MS)
        query = f"before:{end_ms // 1000 + 1}"
        if first_ms >= 1000:
            query = f"after:{first_ms // 1000 - 1} {query}"
        scan = _Scan()
        try:
            self._register_messages(
                row,
                context,
                label_index,
                scan,
                query=query,
                first_ms=first_ms,
                end_ms=end_ms,
                has_attachment=has_attachment,
                labels=labels,
                check_time=partial(
                    self._check_time, context, _LOOK_BACK_RESERVE_MS
                ),
            )
        except EmailReaderError as error:
            if error.code in (*_LIMIT_CODES, "insufficient_execution_time"):
                if scan.unreadable:
                    raise scan.unreadable[0] from None
                return False
            _log_discovery_failure(scan.stage, error, label_index=label_index)
            raise
        except Exception as error:
            _log_discovery_failure(scan.stage, error, label_index=label_index)
            raise
        finally:
            if result is not None:
                result["registered"] += scan.registered
        return True

    def run(
        self, event: Mapping[str, Any], context: object = None
    ) -> dict[str, Any]:
        """Scan the connection's eligible labels or one requested label."""
        selected = event.get("label")
        has_attachment = event.get("has_attachment")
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
            configured = [
                row
                for row in self._dynamodb.get_items(self._labels_table)
                if row.get("connection_id") == self._connection_id
            ]
            # Keep every label for overlap checks, even in a one-label run.
            labels = {
                row["label_id"]: row
                for row in configured
                if isinstance(row.get("label_id"), str)
            }
            candidates = [
                row
                for row in configured
                if selected is None or row.get("Label_Name") == selected
            ]
            if selected is not None and not candidates:
                raise EmailReaderError("label_not_configured")
            # Invalid labels stay in the scan so that they fail visibly.
            rows = [
                row
                for row in candidates
                if not _is_valid_label(row)
                or _is_eligible(row, has_attachment=has_attachment)
            ]
            if selected is not None and not rows:
                raise EmailReaderError("label_not_eligible")
            unsupported = sum(
                row.get("is_email_notif") is True
                and notification_template(row.get("Label_Name")) is None
                for row in candidates
            )
            if unsupported and not has_attachment:
                logger.warning(
                    "Notification labels without a template skipped "
                    "[labels=%s]",
                    unsupported,
                    extra={
                        "event": "unsupported_labels_skipped",
                        "labels": unsupported,
                    },
                )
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

        def add_failure(row: Mapping[str, Any], code: str) -> None:
            label_id = row.get("label_id")
            failures.append(
                {
                    "connection_id": self._connection_id,
                    "label_id": label_id if isinstance(label_id, str) else "",
                    "code": code,
                }
            )

        scanned = []
        for label_index, row in enumerate(rows, start=1):
            try:
                result = self._discover_label(
                    row,
                    context,
                    label_index,
                    has_attachment=has_attachment,
                    labels=labels,
                )
            except _UnreadableEmailError as error:
                # Its other emails were read, so its late ones need not wait.
                add_failure(row, error.code)
                scanned.append((label_index, row, None))
            except EmailReaderError as error:
                add_failure(row, error.code)
            else:
                results.append(result)
                scanned.append((label_index, row, result))

        # The new emails of every label come first. This uses what time is left,
        # and starts at another label each month so that none is always last.
        today = datetime.now(timezone.utc)
        start = (today.year * 12 + today.month) % max(1, len(scanned))
        for label_index, row, result in scanned[start:] + scanned[:start]:
            try:
                completed = self._look_back(
                    row,
                    context,
                    label_index,
                    result,
                    has_attachment=has_attachment,
                    labels=labels,
                )
            except EmailReaderError as error:
                # Report each label once.
                if result is not None:
                    results.remove(result)
                    add_failure(row, error.code)
                continue
            if not completed:
                logger.warning(
                    "Email discovery stopped looking back [label_index=%s]",
                    label_index,
                    extra={
                        "event": "discovery_look_back_stopped",
                        "label_index": label_index,
                    },
                )
                break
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
