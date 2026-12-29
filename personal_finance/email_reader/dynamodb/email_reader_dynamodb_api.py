"""Map discovery and extraction records to DynamoDB operations."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from boto3.dynamodb.types import Binary

from email_reader.core.errors import (
    DynamoDBConditionFailedError,
    DynamoDBError,
)
from email_reader.dynamodb.dynamodb_api import DynamoDBApi

_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _scan_cursor_identity(
    key: Mapping[str, Any],
) -> frozenset[tuple[str, Any]]:
    """Compare decoded key values independently of attribute order."""
    components = []
    for name, value in key.items():
        if isinstance(value, Binary):
            value = value.value
        if isinstance(value, bytearray):
            value = bytes(value)
        components.append((name, value))
    try:
        return frozenset(components)
    except TypeError:
        raise DynamoDBError("dynamodb_invalid_response") from None


class EmailReaderDynamoDBApi:
    """Apply email-reader keys and conditions through the shared transport."""

    def __init__(self, api: DynamoDBApi) -> None:
        """Use the injected adapter for DynamoDB request execution."""
        self._api = api

    def get_items(self, table_name: str) -> list[dict[str, Any]]:
        """Return all items and attributes by reading every scan page."""
        return list(self._scan_items(table_name))

    def get_max_timestamp(
        self, table_name: str, field_name: str
    ) -> str | int | Decimal | None:
        """Return the stored value of the latest timestamp, or None if absent.

        Accepts numeric Unix milliseconds and timezone-aware ISO 8601 strings.
        Missing and null fields are skipped. Invalid timestamp values raise.
        """
        self._nonempty_string(field_name)
        latest_value: str | int | Decimal | None = None
        latest_millis: Decimal | None = None
        for item in self._scan_items(table_name, field_name=field_name):
            value = item.get(field_name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(
                value, (str, int, Decimal)
            ):
                raise DynamoDBError("dynamodb_invalid_timestamp")
            millis = self._timestamp_millis(value)
            if latest_millis is None or millis > latest_millis:
                latest_value = value
                latest_millis = millis
        return latest_value

    def update_fields(
        self,
        table_name: str,
        key: Mapping[str, Any],
        fields: Mapping[str, Any],
        *,
        conditions: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Update an existing item if its attributes match the conditions.

        A condition value of None requires the attribute to be absent. A field
        value of None writes DynamoDB NULL. A failed condition raises.
        """
        if not isinstance(key, Mapping) or not key:
            raise DynamoDBError("dynamodb_invalid_request")
        if (
            not isinstance(fields, Mapping)
            or not fields
            or key.keys() & fields.keys()
        ):
            raise DynamoDBError("dynamodb_invalid_request")
        if conditions is not None and not isinstance(conditions, Mapping):
            raise DynamoDBError("dynamodb_invalid_request")

        # Use placeholders so attribute names stay out of the expressions.
        names = {"#item_key": next(iter(key))}
        values: dict[str, Any] = {}
        assignments = []
        for index, (name, value) in enumerate(fields.items()):
            name_alias, value_alias = f"#field{index}", f":value{index}"
            names[name_alias] = self._nonempty_string(name)
            values[value_alias] = value
            assignments.append(f"{name_alias} = {value_alias}")

        # An existence guard prevents update_item from creating a new row.
        checks = ["attribute_exists(#item_key)"]
        for index, (name, expected) in enumerate((conditions or {}).items()):
            name_alias = f"#check{index}"
            names[name_alias] = self._nonempty_string(name)
            if expected is None:
                checks.append(f"attribute_not_exists({name_alias})")
            else:
                value_alias = f":expected{index}"
                values[value_alias] = expected
                checks.append(f"{name_alias} = {value_alias}")

        return self._api.update_item(
            table_name,
            key,
            "SET " + ", ".join(assignments),
            condition_expression=" AND ".join(checks),
            expression_attribute_names=names,
            expression_attribute_values=values,
        )

    def insert_record(
        self, table_name: str, item: Mapping[str, Any], *, partition_key: str
    ) -> bool:
        """Insert one item and report whether its full key was new."""
        self._nonempty_string(partition_key)
        if not isinstance(item, Mapping) or partition_key not in item:
            raise DynamoDBError("dynamodb_invalid_request")
        try:
            self._api.put_item(
                table_name,
                item,
                condition_expression="attribute_not_exists(#item_key)",
                expression_attribute_names={"#item_key": partition_key},
            )
        except DynamoDBConditionFailedError:
            return False
        return True

    def get_label(
        self, table_name: str, connection_id: str, label_id: str
    ) -> dict[str, Any] | None:
        """Read one watched label by its connection and label IDs."""
        return self._api.get_item(
            table_name, self._label_key(connection_id, label_id)
        )

    def insert_label(
        self,
        table_name: str,
        connection_id: str,
        label_id: str,
        label_name: str,
    ) -> bool:
        """Add a watched label with its initial scan still pending."""
        item = {
            **self._label_key(connection_id, label_id),
            "Label_Name": self._nonempty_string(label_name),
            "Processed": False,
        }
        return self.insert_record(
            table_name, item, partition_key="connection_id"
        )

    def save_label_checkpoint(
        self,
        table_name: str,
        connection_id: str,
        label_id: str,
        history_id: str,
        *,
        expected_history_id: str | None,
    ) -> None:
        """Commit progress after registration if the prior cursor matches."""
        if expected_history_id is not None:
            self._nonempty_string(expected_history_id)
        self.update_fields(
            table_name,
            self._label_key(connection_id, label_id),
            {
                "history_id": self._nonempty_string(history_id),
                "Processed": True,
            },
            conditions={"history_id": expected_history_id},
        )

    def get_email(
        self, table_name: str, connection_id: str, message_id: str
    ) -> dict[str, Any] | None:
        """Read one registered message by its connection and message IDs."""
        return self._api.get_item(
            table_name,
            {
                "connection_id": self._nonempty_string(connection_id),
                "message_id": self._nonempty_string(message_id),
            },
        )

    def registrations_for_label(
        self, table_name: str, connection_id: str, label: str
    ):
        """Read only projected registration metadata for an operator review."""
        fields = (
            "message_id",
            "selected_label",
            "sender",
            "subject",
            "received_at_local",
            "received_at_utc",
            "thread_id",
            "extraction_status",
            "mail_export",
            "extraction_objects",
            "processing_type",
            "has_attachment",
        )
        names = {f"#f{i}": name for i, name in enumerate(fields)}
        cursor = None
        seen = set()
        while True:
            page = self._api.query(
                table_name,
                "#connection = :connection",
                filter_expression="#f1 = :label",
                projection_expression=", ".join(names),
                expression_attribute_names={
                    **names,
                    "#connection": "connection_id",
                },
                expression_attribute_values={
                    ":connection": connection_id,
                    ":label": label,
                },
                consistent_read=True,
                exclusive_start_key=cursor,
            )
            yield from page["items"]
            cursor = page["last_evaluated_key"]
            if cursor is None:
                return
            marker = _scan_cursor_identity(cursor)
            if marker in seen:
                raise DynamoDBError("dynamodb_invalid_pagination")
            seen.add(marker)

    def insert_email(
        self, table_name: str, metadata: Mapping[str, Any]
    ) -> bool:
        """Register one email and preserve any existing record."""
        if not isinstance(metadata, Mapping):
            raise DynamoDBError("dynamodb_invalid_request")
        self._nonempty_string(metadata.get("connection_id"))
        self._nonempty_string(metadata.get("message_id"))
        return self.insert_record(
            table_name, metadata, partition_key="connection_id"
        )

    def _scan_items(
        self, table_name: str, *, field_name: str | None = None
    ) -> Iterator[dict[str, Any]]:
        """Yield items from all pages, optionally projecting one field."""
        start_key = None
        seen_keys: set[frozenset[tuple[str, Any]]] = set()
        projection = None if field_name is None else "#timestamp"
        names = None if field_name is None else {"#timestamp": field_name}
        while True:
            page = self._api.scan(
                table_name,
                projection_expression=projection,
                expression_attribute_names=names,
                exclusive_start_key=start_key,
            )
            yield from page["items"]
            # Only exhaustion of the cursor ends the scan.
            start_key = page["last_evaluated_key"]
            if start_key is None:
                return
            cursor = _scan_cursor_identity(start_key)
            if cursor in seen_keys:
                raise DynamoDBError("dynamodb_invalid_pagination")
            seen_keys.add(cursor)

    def _label_key(self, connection_id: str, label_id: str) -> dict[str, str]:
        """Build the composite key shared by label operations."""
        return {
            "connection_id": self._nonempty_string(connection_id),
            "label_id": self._nonempty_string(label_id),
        }

    @staticmethod
    def _nonempty_string(value: Any) -> str:
        """Require a string with at least one non-whitespace character."""
        if not isinstance(value, str) or not value.strip():
            raise DynamoDBError("dynamodb_invalid_request")
        return value

    @staticmethod
    def _timestamp_millis(value: str | int | Decimal) -> Decimal:
        """Normalize timestamps to milliseconds for exact comparisons."""
        if isinstance(value, str):
            try:
                timestamp = datetime.fromisoformat(value)
            except ValueError:
                raise DynamoDBError("dynamodb_invalid_timestamp") from None
            if timestamp.utcoffset() is None:
                raise DynamoDBError("dynamodb_invalid_timestamp")
            # Integer microseconds preserve precision across both formats.
            micros = (timestamp - _UNIX_EPOCH) // timedelta(microseconds=1)
            return Decimal(micros) / 1000
        millis = Decimal(value)
        if not millis.is_finite():
            raise DynamoDBError("dynamodb_invalid_timestamp")
        return millis
