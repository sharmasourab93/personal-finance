"""Placeholder for inserting statement transactions into Aurora Serverless."""

from typing import Any


class AuroraWriter:
    """Accept grouped extraction payloads independently of PDF readers."""

    def insert_transactions(
        self, payload: dict[str, list[dict[str, Any]]]
    ) -> bool:
        """Eventually return True after a durable, duplicate-safe database save.

        Implementations must raise on failure or return False. No connection,
        schema, or SQL is implemented yet; this placeholder cannot report success.
        """

        raise NotImplementedError("Aurora transaction insertion is not implemented")
