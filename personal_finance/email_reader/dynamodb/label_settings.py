"""Read the S3 path of a label from the label table."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from email_reader.core.errors import EmailReaderError
from email_reader.core.routing import label_path

if TYPE_CHECKING:
    from email_reader.core.contracts import StatementSettingsProvider
    from email_reader.core.models import Connection, StatementSettings
    from email_reader.dynamodb.email_reader_dynamodb_api import (
        EmailReaderDynamoDBApi,
    )


class LabelSettingsProvider:
    """Join the path in the label table with the password in SSM."""

    def __init__(
        self,
        dynamodb: EmailReaderDynamoDBApi,
        *,
        table_name: str,
        passwords: StatementSettingsProvider,
    ) -> None:
        self._dynamodb = dynamodb
        self._table_name = table_name
        self._passwords = passwords

    def get_settings(
        self, connection: Connection, label: str
    ) -> StatementSettings:
        """Use the path from SSM only while the label's row has none."""
        settings = self._passwords.get_settings(connection, label)
        path = self._path(connection, label)
        return settings if path is None else replace(settings, s3_prefix=path)

    def _path(self, connection: Connection, label: str) -> str | None:
        """Read the table each time, so that a retry sees a corrected path."""
        if not self._table_name:
            return None
        # An email keeps the name of its label, not always the label ID.
        paths = {
            label_path(row)
            for row in self._dynamodb.get_items(self._table_name)
            if row.get("connection_id") == connection["connection_id"]
            and row.get("Label_Name") == label
        }
        if len(paths) > 1:
            raise EmailReaderError("invalid_statement_s3_prefix")
        return paths.pop() if paths else None
