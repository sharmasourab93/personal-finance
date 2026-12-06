"""Document classification and deterministic paths, independent of storage APIs."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import (
    Destination,
    DestinationSnapshot,
    DocumentRoute,
    EmailAttachment,
)


def _component(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise EmailReaderError("invalid_key_component")
    if value in {".", ".."}:
        return value.replace(".", "%2E")
    return quote(value, safe="-_.~")


def _folder(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value.startswith("/")
        or "\\" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise EmailReaderError("invalid_folder_configuration")
    return "/".join(_component(part) for part in value.split("/"))


def load_label_rules(configuration: str) -> tuple[DocumentRoute, ...]:
    """Parse a resolved JSON label parameter without reading files or AWS.

    The caller supplies the entire JSON object, for example from
    GMAIL_LABEL_CONFIG. File paths and SSM parameter names are not JSON values.
    """
    if not isinstance(configuration, str) or not configuration.strip():
        raise EmailReaderError("invalid_label_configuration")
    try:
        raw = json.loads(configuration)
    except ValueError:
        raise EmailReaderError("invalid_label_configuration") from None
    if not isinstance(raw, dict) or not raw:
        raise EmailReaderError("invalid_label_configuration")
    rules = []
    for name, values in raw.items():
        if not isinstance(name, str) or not name or not isinstance(values, dict):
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
    """Routing policy shared by discovery and extraction; performs no uploads."""

    def __init__(
        self,
        routes: Mapping[str, Sequence[DocumentRoute]],
        *,
        bucket: str,
        metadata_prefix: str,
        processed_prefix: str,
    ) -> None:
        if not isinstance(bucket, str) or not bucket:
            raise EmailReaderError("s3_configuration_missing")
        self._bucket = bucket
        self._metadata_prefix = _folder(metadata_prefix.strip("/"))
        self._processed_prefix = _folder(processed_prefix.strip("/"))
        if (
            self._metadata_prefix == self._processed_prefix
            or self._metadata_prefix.startswith(self._processed_prefix + "/")
            or self._processed_prefix.startswith(self._metadata_prefix + "/")
        ):
            raise EmailReaderError("overlapping_s3_prefixes")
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
        routes = self._routes.get(provider.strip().lower())
        if not routes:
            raise EmailReaderError("provider_routing_not_configured")
        return tuple(routes)

    def select_route(self, provider: str, labels: Sequence[str]) -> DocumentRoute:
        configured = self._routes.get(provider.strip().lower(), {})
        candidates = [
            configured[label] for label in set(labels).intersection(configured)
        ]
        if not candidates:
            raise EmailReaderError("no_configured_label")
        return min(candidates, key=lambda route: (route.priority, route.label))

    def destination_snapshot(
        self, user_id: str, connection_id: str, message_id: str, route: DocumentRoute
    ) -> DestinationSnapshot:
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
        # Ignore the self-referential key so retries derive the same revision.
        snapshot = dict(metadata)
        snapshot.pop("metadata_s3_key", None)
        try:
            content = json.dumps(
                snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False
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
        identity = hashlib.sha256(attachment.attachment_id.encode("utf-8")).hexdigest()
        filename = attachment.filename or "document.pdf"
        stem = filename[:-4] if filename.lower().endswith(".pdf") else filename
        return {
            "bucket": bucket,
            "key": prefix + "/" + identity + "-" + _component(stem) + ".pdf",
        }
