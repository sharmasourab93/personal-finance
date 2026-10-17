"""Coordinate statement extraction followed by database insertion."""

from typing import Any

from book_keeper.database_writer import AuroraWriter
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)


class StatementPersistenceError(RuntimeError):
    """Database insertion did not confirm that the payload was saved."""


class BookKeeper:
    """Compose the existing statement reader and the Aurora writer."""

    def __init__(
        self,
        statement_reader: StatementExtractionService | None = None,
        database_writer: AuroraWriter | None = None,
    ) -> None:
        self.statement_reader = (
            statement_reader if statement_reader is not None else build_default_service()
        )
        self.database_writer = (
            database_writer if database_writer is not None else AuroraWriter()
        )

    def process_statement(self, location: str) -> dict[str, list[dict[str, Any]]]:
        """Extract one document and return its payload only after a confirmed save."""

        payload = self.statement_reader.extract_many([location])
        print(payload)
        if self.database_writer.insert_transactions(payload) is not True:
            raise StatementPersistenceError("Database insertion did not confirm success")
        return payload
