"""Local filesystem document store.

The store reads PDFs from local paths and returns bytes to keep downstream PDF
handling independent from filesystem location details.
"""

from __future__ import annotations

from pathlib import Path

from book_keeper.statement_readers.exceptions import (
    DocumentNotFoundError,
    DocumentReadError,
)
from book_keeper.statement_readers.models.statement_input import StatementInput


class LocalDocumentStore:
    """Reads statement files from the local filesystem."""

    def can_handle(self, location: str) -> bool:
        """Return whether the location is a local path."""

        if "://" not in location:
            return True

        # Windows absolute paths can look like "G:/..." after normalization.
        return len(location) > 1 and location[1] == ":"

    def read(
        self, location: str, *, version_id: str | None = None
    ) -> StatementInput:
        """Read the local file into a statement input."""

        if version_id is not None:
            raise DocumentReadError("Object versions require S3 storage")
        path = Path(location)
        if not path.exists():
            raise DocumentNotFoundError(
                f"Statement file not found: {location}"
            )
        if not path.is_file():
            raise DocumentReadError(
                f"Statement location is not a file: {location}"
            )

        try:
            content = path.read_bytes()
        except OSError as exc:
            raise DocumentReadError(
                f"Could not read statement file: {location}"
            ) from exc

        return StatementInput(
            source_uri=str(path),
            content=content,
            metadata={"storage": "local"},
        )
