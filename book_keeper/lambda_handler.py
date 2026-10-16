"""Process raw S3 notifications delivered through SNS and SQS.

Lambda entry point: lambda_handler.handler for a flattened ZIP, or
book_keeper.lambda_handler.handler when retaining the package directory.
Any failure raises, so the entire SQS batch uses standard retry behavior.
"""

import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

# A flattened Lambda ZIP has this file, book_keeper.py, and the subpackages at
# its root. Restore the package namespace once so existing absolute imports
# resolve exactly as they do from the repository, without changing the readers.
if not __package__ and "book_keeper" not in sys.modules:
    package_directory = Path(__file__).resolve().parent
    package_spec = spec_from_file_location(
        "book_keeper",
        package_directory / "__init__.py",
        submodule_search_locations=[str(package_directory)],
    )
    if package_spec is None or package_spec.loader is None:
        raise ImportError("Could not initialize the BookKeeper package")
    package_module = module_from_spec(package_spec)
    sys.modules["book_keeper"] = package_module
    try:
        package_spec.loader.exec_module(package_module)
    except Exception:
        del sys.modules["book_keeper"]
        raise

from book_keeper.book_keeper import BookKeeper


class StatementIngestionError(RuntimeError):
    """An SQS batch could not be completely extracted and persisted."""


def handler(event: dict[str, Any], context: object) -> dict[str, int]:
    """Read SQS messages and acknowledge only a completely successful batch.

    Exceptions are sanitized: message bodies, paths, extracted transactions,
    passwords, and underlying AWS errors are never included in diagnostics.
    """

    try:
        messages = event.get("Records")
        if not isinstance(messages, list) or not messages:
            raise ValueError("Expected a nonempty SQS batch")

        # Validate every notification before starting extraction or persistence.
        locations = [
            location
            for message in messages
            for location in _statement_locations(message)
        ]
        if not locations:
            return {"processed_statements": 0}

        keeper = BookKeeper()
        for location in locations:
            keeper.process_statement(location)
    except Exception:
        # A normal return containing success=False would still acknowledge SQS.
        raise StatementIngestionError(
            "Statement processing failed; the SQS batch must be retried"
        ) from None

    return {"processed_statements": len(locations)}


def _statement_locations(message: dict[str, Any]) -> list[str]:
    """Extract decoded S3 URIs from a raw-notification SQS message body."""

    if not isinstance(message, dict) or message.get("eventSource") != "aws:sqs":
        raise ValueError("Expected an SQS message")
    notification = json.loads(message["body"])
    if not isinstance(notification, dict):
        raise ValueError("Expected an S3 notification object")

    # S3 sends a distinct payload when a bucket notification is configured.
    if (
        notification.get("Service") == "Amazon S3"
        and notification.get("Event") == "s3:TestEvent"
    ):
        return []

    records = notification.get("Records")
    if not isinstance(records, list) or not records:
        raise ValueError("Expected S3 object-created records")

    locations = []
    for record in records:
        if (
            record.get("eventSource") != "aws:s3"
            or not isinstance(record.get("eventName"), str)
            or not record["eventName"].startswith("ObjectCreated:")
        ):
            raise ValueError("Expected an S3 object-created event")
        bucket = record["s3"]["bucket"]["name"]
        encoded_key = record["s3"]["object"]["key"]
        if not isinstance(bucket, str) or not bucket or not isinstance(encoded_key, str):
            raise ValueError("Expected an S3 bucket and object key")
        key = unquote_plus(encoded_key, errors="strict")
        # The existing URI-based store treats ?/# as URL delimiters and strips
        # leading slashes. Reject these rather than accidentally read another key.
        if not key or key.startswith("/") or "?" in key or "#" in key:
            raise ValueError("Object key cannot be represented by the current S3 store")
        locations.append(f"s3://{bucket}/{key}")
    return locations
