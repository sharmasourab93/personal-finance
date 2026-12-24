"""Input model that represents a fetched statement document.

The storage layer reads from local disk, S3, or future providers and returns
this model. Parser code consumes only this model, so it does not need to know
where the PDF came from.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any


@dataclass(frozen=True, slots=True)
class StatementInput:
    """Contains statement bytes and source metadata."""

    source_uri: str
    content: bytes
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def file_name(self) -> str:
        """Return the final path segment from the source URI."""

        return PurePosixPath(self.source_uri.replace("\\", "/")).name

    @property
    def parent_name(self) -> str | None:
        """Return the source parent folder name when it is available."""

        parent = PurePosixPath(self.source_uri.replace("\\", "/")).parent
        return parent.name if parent.name not in {"", "."} else None
