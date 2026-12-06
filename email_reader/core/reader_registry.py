"""Explicit provider registry implementing the email reader strategy boundary."""

from __future__ import annotations

from collections.abc import Mapping

from email_reader.core.contracts import EmailReader
from email_reader.core.errors import EmailReaderError


class EmailReaderRegistry:
    """Register another provider without editing discovery or extraction."""

    def __init__(self, readers: Mapping[str, EmailReader] | None = None) -> None:
        self._readers: dict[str, EmailReader] = {}
        for provider, reader in (readers or {}).items():
            self.register(provider, reader)

    def register(self, provider: str, reader: EmailReader) -> None:
        if not isinstance(provider, str) or not provider.strip():
            raise EmailReaderError("invalid_email_provider")
        key = provider.strip().lower()
        if key in self._readers:
            raise EmailReaderError("duplicate_email_provider")
        self._readers[key] = reader

    def resolve(self, provider: str) -> EmailReader:
        if not isinstance(provider, str):
            raise EmailReaderError("invalid_email_provider")
        reader = self._readers.get(provider.strip().lower())
        if reader is None:
            raise EmailReaderError("unsupported_email_provider")
        return reader
