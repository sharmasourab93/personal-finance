"""Placeholder for inserting statement transactions into Aurora Serverless."""

from functools import cached_property
from typing import Any

from book_keeper.database_writer.aurora_client import AuroraClient


class AuroraWriter:
    """Accept grouped extraction payloads independently of PDF readers."""

    @cached_property
    def client(self) -> AuroraClient:
        """Build the Data API client when a database operation needs it."""
        return AuroraClient()

    def insert_transactions(
        self, payload: dict[str, list[dict[str, Any]]]
    ) -> bool:
        """Eventually return True after a durable, duplicate-safe database save.

        Implementations must raise on failure or return False. The insert SQL
        is still pending, so this placeholder cannot report success.
        """

        raise NotImplementedError("Aurora transaction insertion is not implemented")
