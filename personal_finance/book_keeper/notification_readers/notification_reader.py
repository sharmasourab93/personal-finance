"""Read one version 3 notification from an exact S3 object version."""

import json
import re
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from book_keeper.ingestion_models import StatementRevision
from book_keeper.notification_readers.models import (
    InvalidNotificationPayload,
    TransactionNotification,
    UnsupportedNotificationPath,
    UnsupportedNotificationSchema,
)
from book_keeper.statement_readers.storage.s3_document_store import (
    S3DocumentStore,
)

_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
_PATH = re.compile(
    r"(?P<folders>(?:[^/]+/)*)transactions/(?P<year>[0-9]{4})/"
    rf"(?P<month>{'|'.join(_MONTHS)})/(?P<message_key>[0-9a-f]{{64}})\.json"
)
_ENVELOPE = {
    "schema_version",
    "provider",
    "processing_type",
    "message_id",
    "thread_id",
    "selected_label",
    "from",
    "to",
    "subject",
    "received_at_utc",
    "received_at_local",
    "processed_at",
    "body",
}
_BODY = {
    "transaction_date",
    "posted_date",
    "description",
    "direction",
    "amount",
    "currency",
    "reward_points",
    "source_comments",
    "institution_code",
    "statement_type",
    "account_reference",
    "reference_number",
    "running_balance",
    "value_date",
    "transaction_time",
    "source_page_number",
}
# Labels can carry both bank and card alerts, so the body decides.
_STATEMENT_TYPES = {
    "federal_credit_card": "credit_card",
    "hdfc_bank_account": "bank_account",
    "hdfc_credit_card": "credit_card",
    "icici_bank_account": "bank_account",
    "icici_credit_card": "credit_card",
    "sbi_bank_account": "bank_account",
    "sbi_credit_card": "credit_card",
}
_MAX_BIGINT = 2**63 - 1


class NotificationReader:
    """Validate every field and raise instead of guessing a value."""

    def __init__(
        self, bucket: str, prefix: str, *, store: S3DocumentStore | None = None
    ) -> None:
        """Trust notifications only under one bucket and key prefix."""
        self._bucket = bucket
        self._prefix = prefix
        self._store = store or S3DocumentStore()

    def check_path(self, revision: StatementRevision) -> re.Match[str]:
        """Require the exact location that Email Reader writes to."""
        match = None
        if (
            self._bucket
            and self._prefix.endswith("/")
            and revision.bucket == self._bucket
            and revision.key.startswith(self._prefix)
        ):
            match = _PATH.fullmatch(revision.key[len(self._prefix) :])
        if match is None or any(
            folder.strip() in {"", ".", ".."}
            for folder in match["folders"].split("/")[:-1]
        ):
            raise UnsupportedNotificationPath(
                "Expected an approved notification path"
            )
        return match

    def read(self, revision: StatementRevision) -> TransactionNotification:
        """Read the exact version and return its single transaction."""
        path = self.check_path(revision)
        content = self._store.read(
            revision.location, version_id=revision.version_id
        ).content
        document = _decode(content)
        _check_schema(document)
        body = document["body"]
        if (
            set(document) != _ENVELOPE
            or not isinstance(body, dict)
            or set(body) != _BODY
        ):
            raise InvalidNotificationPayload("Unexpected fields")

        received = _instant(document["received_at_utc"])
        local = _instant(document["received_at_local"])
        # The folder is the local month of receipt, not of the transaction.
        if received != local or (local.year, _MONTHS[local.month - 1]) != (
            int(path["year"]),
            path["month"],
        ):
            raise InvalidNotificationPayload("Inconsistent receipt time")

        institution = _text(body["institution_code"])
        statement_type = _text(body["statement_type"])
        if _STATEMENT_TYPES.get(institution) != statement_type:
            raise InvalidNotificationPayload("Unknown instrument")
        if body["source_page_number"] is not None:
            raise InvalidNotificationPayload("An email has no page number")

        return TransactionNotification(
            message_key=path["message_key"],
            schema_version=document["schema_version"],
            provider=document["provider"],
            message_id=_text(document["message_id"]),
            thread_id=_text(document["thread_id"]),
            selected_label=_text(document["selected_label"]),
            received_at=received,
            processed_at=_instant(document["processed_at"]),
            transaction_date=_date(body["transaction_date"]),
            posted_date=_optional(_date, body["posted_date"]),
            description=_text(body["description"]),
            direction=_matching(r"credit|debit", body["direction"]),
            amount=Decimal(_matching(r"\d+(?:\.\d+)?", body["amount"])),
            currency=_matching(r"[A-Z]{3}", body["currency"]),
            reward_points=_optional(_integer, body["reward_points"]),
            source_comments=_optional(_text, body["source_comments"]),
            institution_code=institution,
            statement_type=statement_type,
            account_reference=_optional(_text, body["account_reference"]),
            reference_number=_optional(_text, body["reference_number"]),
            running_balance=_optional(_balance, body["running_balance"]),
            value_date=_optional(_date, body["value_date"]),
            transaction_time=_optional(_time, body["transaction_time"]),
            source_page_number=None,
        )


def _decode(content: bytes) -> dict[str, Any]:
    """Accept one UTF-8 JSON object whose keys never repeat."""

    def unique(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Repeated key")
        return fields

    try:
        document = json.loads(
            content.decode("utf-8"), object_pairs_hook=unique
        )
    except (ValueError, RecursionError):
        raise InvalidNotificationPayload("Invalid JSON") from None
    if not isinstance(document, dict):
        raise InvalidNotificationPayload("Expected a JSON object")
    return document


def _check_schema(document: dict[str, Any]) -> None:
    version = document.get("schema_version")
    if (
        type(version) is not int
        or version != 3
        or document.get("provider") != "gmail"
        or document.get("processing_type") != "NOTIFICATION"
        or "body" not in document
    ):
        raise UnsupportedNotificationSchema("Expected a version 3 alert")


def _optional(parse, value: object) -> Any:
    return None if value is None else parse(value)


def _text(value: object) -> str:
    """Keep text unchanged. PostgreSQL cannot store NUL or lone surrogates."""
    if (
        not isinstance(value, str)
        or not value.strip()
        or re.search("[\x00\ud800-\udfff]", value)
    ):
        raise InvalidNotificationPayload("Expected text")
    return value


def _matching(pattern: str, value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        pattern, value, re.ASCII
    ):
        raise InvalidNotificationPayload("Unexpected format")
    return value


def _balance(value: object) -> Decimal:
    return Decimal(_matching(r"-?\d+(?:\.\d+)?", value))


def _integer(value: object) -> int:
    # bool is a subclass of int.
    if type(value) is not int or abs(value) > _MAX_BIGINT:
        raise InvalidNotificationPayload("Expected an integer")
    return value


def _date(value: object) -> date:
    text = _matching(r"\d{4}-\d{2}-\d{2}", value)
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise InvalidNotificationPayload("Invalid date") from None


def _time(value: object) -> time:
    text = _matching(r"\d{2}:\d{2}(?::\d{2})?", value)
    try:
        return time.fromisoformat(text)
    except ValueError:
        raise InvalidNotificationPayload("Invalid time") from None


def _instant(value: object) -> datetime:
    """Require an explicit offset. Never assume a time zone."""
    try:
        parsed = datetime.fromisoformat(_text(value))
    except ValueError:
        raise InvalidNotificationPayload("Invalid timestamp") from None
    if parsed.utcoffset() is None:
        raise InvalidNotificationPayload("Expected a time zone offset")
    return parsed
