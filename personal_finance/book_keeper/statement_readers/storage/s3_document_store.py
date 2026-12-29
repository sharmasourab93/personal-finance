"""S3 document store.

The class imports boto3 lazily so local-only executions do not need AWS
dependencies. It is wired through the same ``DocumentStore`` interface as local
files.
"""

from __future__ import annotations

from urllib.parse import urlparse

from book_keeper.statement_readers.exceptions import (
    DocumentNotFoundError,
    DocumentReadError,
)
from book_keeper.statement_readers.models.statement_input import StatementInput


class S3DocumentStore:
    """Reads statement files from S3 URIs."""

    def can_handle(self, location: str) -> bool:
        """Return whether the location uses the s3:// scheme."""

        return location.lower().startswith("s3://")

    def read(
        self, location: str, *, version_id: str | None = None
    ) -> StatementInput:
        """Read an S3 object into a statement input."""

        bucket, key = self._parse_s3_uri(location)

        try:
            import boto3  # type: ignore[import-not-found]
            from botocore.exceptions import (  # type: ignore[import-not-found]
                ClientError,
            )
        except ImportError as exc:
            raise DocumentReadError(
                "boto3 is required for S3 statement reads"
            ) from exc

        client = boto3.client("s3")
        request = {"Bucket": bucket, "Key": key}
        if version_id is not None:
            request["VersionId"] = version_id

        try:
            response = client.get_object(**request)
            content = response["Body"].read()
        except ClientError as exc:
            error_code = exc.response.get("Error", {}).get("Code")
            if error_code in {
                "NoSuchBucket",
                "NoSuchKey",
                "NoSuchVersion",
                "404",
            }:
                raise DocumentNotFoundError(
                    f"S3 statement not found: {location}"
                ) from exc
            raise DocumentReadError(
                f"Could not read S3 statement: {location}"
            ) from exc

        metadata = {"storage": "s3", "bucket": bucket, "key": key}
        if version_id is not None:
            metadata["version_id"] = version_id
        return StatementInput(
            source_uri=location,
            content=content,
            metadata=metadata,
        )

    @staticmethod
    def _parse_s3_uri(location: str) -> tuple[str, str]:
        """Parse and validate an S3 URI."""

        parsed = urlparse(location)
        if parsed.scheme != "s3" or not parsed.netloc or not parsed.path:
            raise DocumentReadError(f"Invalid S3 URI: {location}")

        return parsed.netloc, parsed.path.lstrip("/")
