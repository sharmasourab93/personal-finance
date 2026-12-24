"""Standalone S3 adapter for private JSON and validated PDF storage."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Mapping
from typing import Any

from email_reader.core.contracts import PdfValidator
from email_reader.core.errors import StorageError
from email_reader.core.models import Destination, StorageResult

_LOGGER = logging.getLogger(__name__)
_MAX_PUT_ATTEMPTS = 3
_CONFLICT_RETRY_DELAY_SECONDS = 0.1
_ATTACHMENT_SOURCE = "attachment-source"


class S3Api:
    """Store private documents at destinations supplied by the caller."""

    def __init__(self, client: Any, pdf_validator: PdfValidator) -> None:
        """Use the caller's S3 client and PDF validator."""
        self._client = client
        self._pdf_validator = pdf_validator

    @staticmethod
    def _error_code(error: Exception) -> str:
        """Read the service code used to classify an S3 failure."""
        response = getattr(error, "response", {})
        if isinstance(response, dict):
            details = response.get("Error", {})
            if isinstance(details, dict):
                return str(details.get("Code", ""))
        return ""

    @staticmethod
    def _validate_destination(destination: Destination) -> tuple[str, str]:
        """Check the bucket and key before issuing an S3 request."""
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
        """Check the object and propagate access or transport failures."""
        self._validate_destination({"bucket": bucket, "key": key})
        try:
            self._client.head_object(Bucket=bucket, Key=key)
        except Exception as error:
            if self._error_code(error) in {"404", "NoSuchKey", "NotFound"}:
                return False
            _LOGGER.warning("S3 object check failed [reason=s3_head_failed]")
            raise StorageError("s3_head_failed") from None
        return True

    def _put(
        self,
        content: bytes,
        destination: Destination,
        content_type: str,
        pdf: bool = False,
        source_id: str | None = None,
    ) -> StorageResult:
        """Create the object or accept a matching prior write."""
        bucket, key = self._validate_destination(destination)
        metadata = {"sha256": hashlib.sha256(content).hexdigest()}
        if pdf:
            metadata["pdf-validation"] = "readable-unencrypted-v1"
        if source_id is not None:
            metadata[_ATTACHMENT_SOURCE] = source_id

        for attempt in range(_MAX_PUT_ATTEMPTS):
            try:
                # Bucket defaults control object ownership and encryption.
                self._client.put_object(
                    Bucket=bucket,
                    Key=key,
                    Body=content,
                    ContentType=content_type,
                    Metadata=metadata,
                    IfNoneMatch="*",
                )
                _LOGGER.debug(
                    "S3 object created [content_type=%s]", content_type
                )
                return {"bucket": bucket, "key": key, "created": True}
            except Exception as error:
                code = self._error_code(error)
                if code in {"412", "PreconditionFailed"}:
                    self._verify_existing_object(
                        bucket, key, content_type, metadata
                    )
                    _LOGGER.debug(
                        "S3 matching object reused [content_type=%s]",
                        content_type,
                    )
                    return {"bucket": bucket, "key": key, "created": False}

                # A concurrent write can fail before S3 settles the condition.
                if (
                    code in {"409", "ConditionalRequestConflict"}
                    and attempt < _MAX_PUT_ATTEMPTS - 1
                ):
                    _LOGGER.warning(
                        "Retrying S3 write conflict [content_type=%s "
                        "attempt=%d max_attempts=%d]",
                        content_type,
                        attempt + 1,
                        _MAX_PUT_ATTEMPTS,
                    )
                    time.sleep(_CONFLICT_RETRY_DELAY_SECONDS * 2**attempt)
                    continue
                _LOGGER.warning(
                    "S3 upload failed [content_type=%s attempt=%d "
                    "reason=s3_upload_failed]",
                    content_type,
                    attempt + 1,
                )
                raise StorageError("s3_upload_failed") from None
        raise StorageError("s3_upload_failed")

    def _verify_existing_object(
        self,
        bucket: str,
        key: str,
        content_type: str,
        metadata: Mapping[str, str],
    ) -> None:
        """Require matching content metadata before accepting a retry."""
        try:
            existing = self._client.head_object(Bucket=bucket, Key=key)
        except Exception:
            existing = None

        existing_type, existing_metadata = (
            (existing.get("ContentType"), existing.get("Metadata", {}))
            if isinstance(existing, Mapping)
            else (None, None)
        )
        if not isinstance(existing_metadata, Mapping):
            _LOGGER.warning(
                "S3 existing object check failed [content_type=%s "
                "reason=s3_existing_object_check_failed]",
                content_type,
            )
            raise StorageError("s3_existing_object_check_failed") from None

        source_id = metadata.get(_ATTACHMENT_SOURCE)
        if (
            source_id is not None
            and existing_metadata.get(_ATTACHMENT_SOURCE) != source_id
        ):
            raise StorageError("s3_object_name_conflict") from None

        if existing_type != content_type or any(
            existing_metadata.get(field) != value
            for field, value in metadata.items()
        ):
            _LOGGER.warning(
                "S3 existing object did not match [content_type=%s "
                "reason=s3_object_conflict]",
                content_type,
            )
            raise StorageError("s3_object_conflict") from None

    def put_metadata(
        self, metadata: Mapping[str, Any], destination: Destination
    ) -> StorageResult:
        """Encode canonical JSON and store it using a conditional write."""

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

    def put_pdf(
        self,
        pdf_bytes: bytes,
        destination: Destination,
        *,
        source_id: str | None = None,
    ) -> StorageResult:
        """Validate PDF bytes before attempting the conditional write."""

        self._pdf_validator.validate_pdf(pdf_bytes)
        return self._put(
            pdf_bytes,
            destination,
            "application/pdf",
            pdf=True,
            source_id=source_id,
        )
