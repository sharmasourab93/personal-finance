"""Build stable document destinations from caller-supplied configuration."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import (
    Destination,
    DestinationSnapshot,
    DocumentRoute,
    EmailAttachment,
    EmailIdentity,
)

_PDF_EXTENSION = ".pdf"
_DEFAULT_PDF_FILENAME = "document.pdf"
_MAX_S3_KEY_BYTES = 1024
# BookKeeper reads investment emails only from these folders.
_INVESTMENT_FOLDERS = {
    ("statements",): "investments/",
    ("statements", "investments", "zerodha"): "",
    ("statements", "investments", "Vested"): "",
}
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
_FILENAME_ESCAPE = str.maketrans(
    {"%": "%25", "/": "%2F", "\\": "%5C", "?": "%3F", "#": "%23"}
)


def _component(value: str) -> str:
    """Encode a value so it occupies a single object key component."""
    if not isinstance(value, str) or not value:
        raise EmailReaderError("invalid_key_component")
    if value in {".", ".."}:
        return value.replace(".", "%2E")
    return quote(value, safe="-_.~")


def _folder(value: str) -> str:
    """Validate and encode a folder used by the configured document router."""
    if (
        not isinstance(value, str)
        or not value
        or value.startswith("/")
        or "\\" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise EmailReaderError("invalid_folder_configuration")
    return "/".join(_component(part) for part in value.split("/"))


def _pdf_stem(filename: str) -> str:
    """Strip an existing PDF extension before appending the canonical one."""
    if filename.lower().endswith(_PDF_EXTENSION):
        return filename[: -len(_PDF_EXTENSION)]
    return filename


def label_path(row: Mapping[str, Any]) -> str | None:
    """Return the S3 path of a label table row, or None if it has none."""
    path = row.get("s3_path")
    if path is None:
        return None
    if not isinstance(path, str):
        raise EmailReaderError("invalid_statement_s3_prefix")
    _statement_prefix(path)
    return path


def _statement_prefix(prefix: str | None) -> str:
    """Validate the configured prefix without changing its bytes."""
    if prefix is None:
        raise EmailReaderError("statement_route_not_configured")
    parts = prefix.rstrip("/").split("/")
    if any(not part.strip() or part in {".", ".."} for part in parts) or any(
        character in "\\?#" or ord(character) < 32 for character in prefix
    ):
        raise EmailReaderError("invalid_statement_s3_prefix")
    return prefix if prefix.endswith("/") else prefix + "/"


def email_pdf_destination(
    bucket: str,
    prefix: str | None,
    attachment: EmailAttachment,
    *,
    collision_suffix: str | None = None,
) -> Destination:
    """Place a PDF directly under its configured statement prefix."""
    parent = _statement_prefix(prefix)

    # Keep the filename readable and match the case-sensitive PDF filter.
    filename = attachment.filename or _DEFAULT_PDF_FILENAME
    if filename in {".", ".."} or any(
        ord(character) < 32 for character in filename
    ):
        raise EmailReaderError("invalid_attachment_filename")
    stem = _pdf_stem(filename.translate(_FILENAME_ESCAPE))
    suffix = f"-{collision_suffix}" if collision_suffix else ""
    key = f"{parent}{stem}{suffix}{_PDF_EXTENSION}"
    if len(key.encode("utf-8")) > _MAX_S3_KEY_BYTES:
        raise EmailReaderError("invalid_attachment_filename")
    return {"bucket": bucket, "key": key}


def email_json_destination(
    bucket: str,
    prefix: str | None,
    identity: EmailIdentity,
    month: datetime,
    *,
    investment: bool = False,
) -> Destination:
    """Address one transaction email by month and message identity.

    The month is the local receipt time for notifications and the first
    processing time for older registrations. Investment emails go to the shared
    ``investments`` folder, or directly to the folder of Zerodha or Vested.
    """
    parent = _statement_prefix(prefix)
    source = json.dumps(
        (identity["connection_id"], identity["message_id"]),
        separators=(",", ":"),
    )
    message_key = hashlib.sha256(source.encode("utf-8")).hexdigest()
    category = "transactions/"
    if investment:
        folders = tuple(parent.rstrip("/").split("/")[1:])
        if folders not in _INVESTMENT_FOLDERS:
            raise EmailReaderError("invalid_statement_s3_prefix")
        category = _INVESTMENT_FOLDERS[folders]
    folder = f"{category}{month.year:04d}/{_MONTHS[month.month - 1]}"
    key = f"{parent}{folder}/{message_key}.json"
    if len(key.encode("utf-8")) > _MAX_S3_KEY_BYTES:
        raise EmailReaderError("invalid_statement_s3_prefix")
    return {"bucket": bucket, "key": key}


def load_label_rules(configuration: str) -> tuple[DocumentRoute, ...]:
    """Parse resolved JSON label settings into document routes."""
    if not isinstance(configuration, str) or not configuration.strip():
        raise EmailReaderError("invalid_label_configuration")
    try:
        raw = json.loads(configuration)
    except ValueError:
        raise EmailReaderError("invalid_label_configuration") from None
    if not isinstance(raw, dict) or not raw:
        raise EmailReaderError("invalid_label_configuration")
    # Validate label-specific fields before constructing routes.
    rules = []
    for name, values in raw.items():
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(values, dict)
        ):
            raise EmailReaderError("invalid_label_configuration")
        if any(
            not isinstance(values.get(key), str) or not values[key]
            for key in ("source", "document_type", "folder")
        ):
            raise EmailReaderError("invalid_label_configuration")
        alias = values.get("password_alias", name)
        priority = values.get("priority", 0)
        if not isinstance(alias, str) or not alias:
            raise EmailReaderError("invalid_password_alias")
        if (
            isinstance(priority, bool)
            or not isinstance(priority, (int, float))
            or (isinstance(priority, float) and not math.isfinite(priority))
        ):
            raise EmailReaderError("invalid_label_priority")
        _folder(values["folder"])
        rules.append(
            DocumentRoute(
                name,
                values["source"],
                values["document_type"],
                values["folder"],
                alias,
                priority,
            )
        )
    return tuple(rules)


class DocumentRouter:
    """Classify labels and derive metadata and PDF destinations."""

    def __init__(
        self,
        routes: Mapping[str, Sequence[DocumentRoute]],
        *,
        bucket: str,
        metadata_prefix: str,
        processed_prefix: str,
    ) -> None:
        """Validate the destinations and index routes per provider."""
        if not isinstance(bucket, str) or not bucket:
            raise EmailReaderError("s3_configuration_missing")
        self._bucket = bucket
        self._metadata_prefix = _folder(metadata_prefix.strip("/"))
        self._processed_prefix = _folder(processed_prefix.strip("/"))

        # Keep metadata and processed documents in disjoint key ranges.
        if (
            self._metadata_prefix == self._processed_prefix
            or self._metadata_prefix.startswith(self._processed_prefix + "/")
            or self._processed_prefix.startswith(self._metadata_prefix + "/")
        ):
            raise EmailReaderError("overlapping_s3_prefixes")

        # Index normalized providers and require unique labels per provider.
        self._routes: dict[str, dict[str, DocumentRoute]] = {}
        for provider, entries in routes.items():
            if not isinstance(provider, str) or not provider.strip():
                raise EmailReaderError("invalid_email_provider")
            key = provider.strip().lower()
            if key in self._routes:
                raise EmailReaderError("duplicate_email_provider")
            selected = {route.label: route for route in entries}
            if not selected or len(selected) != len(entries):
                raise EmailReaderError("invalid_label_configuration")
            for route in selected.values():
                _folder(route.folder)
            self._routes[key] = selected

    def labels_for(self, provider: str) -> tuple[str, ...]:
        """Return the labels configured for a provider."""
        routes = self._routes.get(provider.strip().lower())
        if not routes:
            raise EmailReaderError("provider_routing_not_configured")
        return tuple(routes)

    def select_route(
        self, provider: str, labels: Sequence[str]
    ) -> DocumentRoute:
        """Select the best-priority route using the label to break ties."""
        configured = self._routes.get(provider.strip().lower(), {})
        candidates = [
            configured[label] for label in set(labels).intersection(configured)
        ]
        if not candidates:
            raise EmailReaderError("no_configured_label")
        return min(candidates, key=lambda route: (route.priority, route.label))

    def destination_snapshot(
        self,
        user_id: str,
        connection_id: str,
        message_id: str,
        route: DocumentRoute,
    ) -> DestinationSnapshot:
        """Capture the processed-document prefix for a message."""
        return {
            "bucket": self._bucket,
            "key_prefix": "/".join(
                (
                    self._processed_prefix,
                    _component(user_id),
                    _component(connection_id),
                    _folder(route.folder),
                    _component(message_id),
                )
            ),
        }

    def metadata_destination(self, metadata: Mapping[str, Any]) -> Destination:
        """Address each distinct metadata revision by its content hash."""
        # Ignore the self-referential key so retries derive the same revision.
        snapshot = dict(metadata)
        snapshot.pop("metadata_s3_key", None)
        try:
            content = json.dumps(
                snapshot,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
            revision = hashlib.sha256(content).hexdigest()
            key = "/".join(
                (
                    self._metadata_prefix,
                    _component(metadata["user_id"]),
                    _component(metadata["connection_id"]),
                    _component(metadata["message_id"]),
                    revision + ".json",
                )
            )
        except Exception:
            raise EmailReaderError("invalid_email_metadata") from None
        return {"bucket": self._bucket, "key": key}

    def pdf_destination(
        self, snapshot: DestinationSnapshot, attachment: EmailAttachment
    ) -> Destination:
        """Derive the object key for an attachment from a saved destination."""
        bucket, prefix = snapshot.get("bucket"), snapshot.get("key_prefix")
        if (
            not isinstance(bucket, str)
            or not bucket
            or not isinstance(prefix, str)
            or not prefix
            or prefix.startswith("/")
            or prefix.endswith("/")
            or "?" in prefix
            or "#" in prefix
        ):
            raise EmailReaderError("invalid_destination_snapshot")
        identity = hashlib.sha256(
            attachment.attachment_id.encode("utf-8")
        ).hexdigest()
        filename = attachment.filename or _DEFAULT_PDF_FILENAME
        stem = _pdf_stem(filename)
        return {
            "bucket": bucket,
            "key": f"{prefix}/{identity}-{_component(stem)}{_PDF_EXTENSION}",
        }
