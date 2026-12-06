"""Standalone S3 adapter for private JSON and validated PDF storage."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping
from typing import Any

from email_reader.contracts import PdfValidator
from email_reader.models import Destination, EmailReaderError, StorageResult


class StorageError(EmailReaderError):
    """A sanitized storage failure without AWS response or content details."""


class S3Api:
    """Store documents through an injected S3 client and PDF validator.

    Configuration, credentials, destination routing, and client construction
    belong to the caller. This adapter can be reused outside email ingestion.
    """

    def __init__(self, client: Any, pdf_validator: PdfValidator) -> None:
        self._client = client
        self._pdf_validator = pdf_validator

    @staticmethod
    def _error_code(error: Exception) -> str:
        response = getattr(error, "response", {})
        if isinstance(response, dict):
            details = response.get("Error", {})
            if isinstance(details, dict):
                return str(details.get("Code", ""))
        return ""

    @staticmethod
    def _validate_destination(destination: Destination) -> tuple[str, str]:
        try:
            bucket, key = destination["bucket"], destination["key"]
        except Exception:
            raise StorageError("invalid_destination") from None
        if (
            not isinstance(bucket, str)
            or not bucket
            or not isinstance(key, str)
            or not key
            or key.startswith("/")
            or "?" in key
            or "#" in key
        ):
            raise StorageError("invalid_destination")
        return bucket, key

    def object_exists(self, bucket: str, key: str) -> bool:
        """Return false only for confirmed absence; never hide access errors."""

        self._validate_destination({"bucket": bucket, "key": key})
        try:
            self._client.head_object(Bucket=bucket, Key=key)
        except Exception as error:
            if self._error_code(error) in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise StorageError("s3_head_failed") from None
        return True

    def _put(
        self,
        content: bytes,
        destination: Destination,
        content_type: str,
        pdf: bool = False,
    ) -> StorageResult:
        bucket, key = self._validate_destination(destination)
        metadata = {"sha256": hashlib.sha256(content).hexdigest()}
        if pdf:
            metadata["pdf-validation"] = "readable-unencrypted-v1"
        for attempt in range(3):
            try:
                # Omit ACLs so objects retain private defaults and support
                # BucketOwnerEnforced ownership. Bucket policy owns encryption.
                self._client.put_object(
                    Bucket=bucket,
                    Key=key,
                    Body=content,
                    ContentType=content_type,
                    Metadata=metadata,
                    IfNoneMatch="*",
                )
                return {"bucket": bucket, "key": key, "created": True}
            except Exception as error:
                code = self._error_code(error)
                if code in {"412", "PreconditionFailed"}:
                    try:
                        existing = self._client.head_object(Bucket=bucket, Key=key)
                    except Exception:
                        raise StorageError("s3_existing_object_check_failed") from None
                    if existing.get("ContentType") != content_type or any(
                        existing.get("Metadata", {}).get(field) != value
                        for field, value in metadata.items()
                    ):
                        raise StorageError("s3_object_conflict") from None
                    return {"bucket": bucket, "key": key, "created": False}
                if code in {"409", "ConditionalRequestConflict"} and attempt < 2:
                    time.sleep(0.1 * 2**attempt)
                    continue
                raise StorageError("s3_upload_failed") from None
        raise StorageError("s3_upload_failed")

    def put_metadata(
        self, metadata: Mapping[str, Any], destination: Destination
    ) -> StorageResult:
        """Upload canonical JSON with immutable, content-checked idempotency."""

        if not isinstance(metadata, Mapping):
            raise StorageError("invalid_metadata")
        try:
            content = json.dumps(
                dict(metadata),
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except Exception:
            raise StorageError("invalid_metadata") from None
        return self._put(content, destination, "application/json")

    def put_pdf(self, pdf_bytes: bytes, destination: Destination) -> StorageResult:
        """Validate every input before upload or an existing-object success."""

        self._pdf_validator.validate_pdf(pdf_bytes)
        return self._put(pdf_bytes, destination, "application/pdf", pdf=True)
