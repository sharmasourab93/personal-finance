"""Factory that chooses a storage adapter for an input location."""

from __future__ import annotations

from book_keeper.statement_readers.exceptions import (
    UnsupportedLocationSchemeError,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.storage.document_store import DocumentStore


class DocumentStoreFactory:
    """Routes a location string to the first matching document store."""

    def __init__(self, stores: list[DocumentStore]) -> None:
        """Create the factory with ordered storage adapters."""

        self._stores = stores

    def read(
        self, location: str, *, version_id: str | None = None
    ) -> StatementInput:
        """Read a statement using the matching storage adapter."""

        for store in self._stores:
            if store.can_handle(location):
                if version_id is not None:
                    return store.read(location, version_id=version_id)
                return store.read(location)

        raise UnsupportedLocationSchemeError(
            f"No document store can handle location: {location}"
        )
