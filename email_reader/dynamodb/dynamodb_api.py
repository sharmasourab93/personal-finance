"""Schema-independent DynamoDB operations through an injected low-level client.

Every operation receives its table, keys and expressions from the caller. Native
Python values use boto3's codecs; Decimal values remain Decimal and floats are
rejected instead of coerced. Query and scan return one page and a continuation key.
No clients, resources, tables, key conventions or application records are created
by this module. Service diagnostics and item contents never enter error messages.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypedDict

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    ParamValidationError,
    PartialCredentialsError,
)

from email_reader.models import EmailReaderError


class DynamoDBError(EmailReaderError):
    """A fixed classification without SDK responses, table names or item values."""


class DynamoDBConditionFailedError(DynamoDBError):
    def __init__(self) -> None:
        super().__init__("dynamodb_condition_failed")


class QueryPage(TypedDict):
    items: list[dict[str, Any]]
    last_evaluated_key: dict[str, Any] | None
    count: int
    scanned_count: int


class DynamoDBApi:
    """Transport adapter; the caller supplies a boto3 DynamoDB low-level client."""

    def __init__(self, client: Any) -> None:
        if client is None or any(
            not callable(getattr(client, operation, None))
            for operation in ("get_item", "put_item", "update_item", "delete_item", "query")
        ):
            raise DynamoDBError("dynamodb_client_not_configured")
        self._client = client
        self._serializer = TypeSerializer()
        self._deserializer = TypeDeserializer()

    def get_item(
        self, table_name: str, key: Mapping[str, Any], consistent_read: bool = True
    ) -> dict[str, Any] | None:
        self._boolean(consistent_read)
        response = self._execute(
            "get_item",
            {
                "TableName": self._string(table_name),
                "Key": self._serialize_key(key),
                "ConsistentRead": consistent_read,
            },
        )
        return self._response_item(response, "Item")

    def put_item(
        self,
        table_name: str,
        item: Mapping[str, Any],
        *,
        condition_expression: str | None = None,
        expression_attribute_names: Mapping[str, str] | None = None,
        expression_attribute_values: Mapping[str, Any] | None = None,
    ) -> None:
        self._execute(
            "put_item",
            {
                "TableName": self._string(table_name),
                "Item": self._serialize_map(item),
                **self._expressions(
                    condition_expression,
                    expression_attribute_names,
                    expression_attribute_values,
                ),
            },
        )

    def update_item(
        self,
        table_name: str,
        key: Mapping[str, Any],
        update_expression: str,
        *,
        condition_expression: str | None = None,
        expression_attribute_names: Mapping[str, str] | None = None,
        expression_attribute_values: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        response = self._execute(
            "update_item",
            {
                "TableName": self._string(table_name),
                "Key": self._serialize_key(key),
                "UpdateExpression": self._string(update_expression),
                "ReturnValues": "ALL_NEW",
                **self._expressions(
                    condition_expression,
                    expression_attribute_names,
                    expression_attribute_values,
                ),
            },
        )
        return self._response_item(response, "Attributes")

    def delete_item(
        self,
        table_name: str,
        key: Mapping[str, Any],
        *,
        condition_expression: str | None = None,
        expression_attribute_names: Mapping[str, str] | None = None,
        expression_attribute_values: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        response = self._execute(
            "delete_item",
            {
                "TableName": self._string(table_name),
                "Key": self._serialize_key(key),
                "ReturnValues": "ALL_OLD",
                **self._expressions(
                    condition_expression,
                    expression_attribute_names,
                    expression_attribute_values,
                ),
            },
        )
        return self._response_item(response, "Attributes")

    def query(
        self,
        table_name: str,
        key_condition_expression: str,
        *,
        expression_attribute_names: Mapping[str, str] | None = None,
        expression_attribute_values: Mapping[str, Any] | None = None,
        filter_expression: str | None = None,
        projection_expression: str | None = None,
        index_name: str | None = None,
        limit: int | None = None,
        exclusive_start_key: Mapping[str, Any] | None = None,
        consistent_read: bool = False,
        scan_index_forward: bool = True,
    ) -> QueryPage:
        """Read one page; an empty item page can still have a continuation key."""
        self._boolean(consistent_read)
        self._boolean(scan_index_forward)
        parameters = {
            "TableName": self._string(table_name),
            "KeyConditionExpression": self._string(key_condition_expression),
            "ConsistentRead": consistent_read,
            "ScanIndexForward": scan_index_forward,
            **self._expressions(
                None, expression_attribute_names, expression_attribute_values
            ),
        }
        for name, value in (
            ("FilterExpression", filter_expression),
            ("ProjectionExpression", projection_expression),
            ("IndexName", index_name),
        ):
            if value is not None:
                parameters[name] = self._string(value)
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise DynamoDBError("dynamodb_invalid_request")
            parameters["Limit"] = limit
        if exclusive_start_key is not None:
            parameters["ExclusiveStartKey"] = self._serialize_key(exclusive_start_key)

        return self._read_page(self._execute("query", parameters))

    def scan(
        self,
        table_name: str,
        *,
        projection_expression: str | None = None,
        expression_attribute_names: Mapping[str, str] | None = None,
        exclusive_start_key: Mapping[str, Any] | None = None,
    ) -> QueryPage:
        """Read one scan page, using the same response shape as query."""
        parameters: dict[str, Any] = {
            "TableName": self._string(table_name),
            **self._expressions(None, expression_attribute_names, None),
        }
        if projection_expression is not None:
            parameters["ProjectionExpression"] = self._string(projection_expression)
        if exclusive_start_key is not None:
            parameters["ExclusiveStartKey"] = self._serialize_key(exclusive_start_key)
        return self._read_page(self._execute("scan", parameters))

    def _read_page(self, response: Mapping[str, Any]) -> QueryPage:
        raw_items = response.get("Items", [])
        if not isinstance(raw_items, list):
            raise DynamoDBError("dynamodb_invalid_response")
        items = [self.deserialize_item(item) for item in raw_items]
        count = self._count(response.get("Count"))
        scanned_count = self._count(response.get("ScannedCount"))
        if count != len(items) or scanned_count < count:
            raise DynamoDBError("dynamodb_invalid_response")
        cursor = response.get("LastEvaluatedKey")
        last_evaluated_key = (
            None if cursor is None or cursor == {} else self.deserialize_item(cursor)
        )
        return {
            "items": items,
            "last_evaluated_key": last_evaluated_key,
            "count": count,
            "scanned_count": scanned_count,
        }

    def deserialize_item(self, image: Mapping[str, Any]) -> dict[str, Any]:
        """Decode a low-level SDK AttributeValue image without application rules.

        Binary values use the SDK's bytes representation. A Lambda JSON stream
        decoder must decode any base64 binary strings before calling this method.
        """
        if not isinstance(image, Mapping) or any(
            not isinstance(name, str) or not name for name in image
        ):
            raise DynamoDBError("dynamodb_invalid_response")
        try:
            for value in image.values():
                self._validate_attribute_value(value)
            return {
                name: self._deserializer.deserialize(dict(value))
                for name, value in image.items()
            }
        except DynamoDBError:
            raise
        except Exception:
            raise DynamoDBError("dynamodb_invalid_response") from None

    @staticmethod
    def _string(value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise DynamoDBError("dynamodb_invalid_request")
        return value

    @staticmethod
    def _boolean(value: Any) -> None:
        if not isinstance(value, bool):
            raise DynamoDBError("dynamodb_invalid_request")

    @staticmethod
    def _count(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise DynamoDBError("dynamodb_invalid_response")
        return value

    def _serialize_map(self, values: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(values, Mapping) or not values or any(
            not isinstance(name, str) or not name for name in values
        ):
            raise DynamoDBError("dynamodb_invalid_request")
        try:
            encoded = {
                name: self._serializer.serialize(value) for name, value in values.items()
            }
            for value in encoded.values():
                self._validate_attribute_value(value)
            return encoded
        except Exception:
            raise DynamoDBError("dynamodb_serialization_failed") from None

    def _serialize_key(self, key: Mapping[str, Any]) -> dict[str, Any]:
        encoded = self._serialize_map(key)
        # Scalar key types are an SDK rule, not a choice of table/index schema.
        for attribute in encoded.values():
            kind, value = next(iter(attribute.items()))
            if kind not in {"S", "N", "B"} or (kind in {"S", "B"} and not value):
                raise DynamoDBError("dynamodb_invalid_request")
        return encoded

    def _expressions(
        self,
        condition: str | None,
        names: Mapping[str, str] | None,
        values: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        parameters: dict[str, Any] = {}
        if condition is not None:
            parameters["ConditionExpression"] = self._string(condition)
        if names is not None:
            if not isinstance(names, Mapping) or not names:
                raise DynamoDBError("dynamodb_invalid_request")
            parameters["ExpressionAttributeNames"] = {
                self._string(name): self._string(value) for name, value in names.items()
            }
        if values is not None:
            parameters["ExpressionAttributeValues"] = self._serialize_map(values)
        return parameters

    def _validate_attribute_value(self, value: Any) -> None:
        """Reject malformed wire values that boto3 otherwise accepts loosely."""
        if not isinstance(value, Mapping) or len(value) != 1:
            raise DynamoDBError("dynamodb_invalid_response")
        kind, payload = next(iter(value.items()))
        valid = False
        if kind == "S":
            valid = isinstance(payload, str)
        elif kind == "N":
            valid = isinstance(payload, str) and self._deserializer.deserialize(
                {"N": payload}
            ).is_finite()
        elif kind == "B":
            valid = isinstance(payload, (bytes, bytearray))
        elif kind == "BOOL":
            valid = isinstance(payload, bool)
        elif kind == "NULL":
            valid = payload is True
        elif kind == "M":
            valid = isinstance(payload, Mapping) and all(
                isinstance(name, str) and bool(name) for name in payload
            )
            if valid:
                for child in payload.values():
                    self._validate_attribute_value(child)
        elif kind == "L":
            valid = isinstance(payload, list)
            if valid:
                for child in payload:
                    self._validate_attribute_value(child)
        elif kind in {"SS", "NS", "BS"}:
            valid = isinstance(payload, list) and bool(payload)
            if valid:
                for child in payload:
                    self._validate_attribute_value({kind[0]: child})
        if not valid:
            raise DynamoDBError("dynamodb_invalid_response")

    def _response_item(
        self, response: Mapping[str, Any], field: str
    ) -> dict[str, Any] | None:
        return self.deserialize_item(response[field]) if field in response else None

    def _execute(self, operation: str, parameters: dict[str, Any]) -> Mapping[str, Any]:
        try:
            response = getattr(self._client, operation)(**parameters)
        except ClientError as error:
            payload = error.response if isinstance(error.response, Mapping) else {}
            details = payload.get("Error")
            service_code = details.get("Code") if isinstance(details, Mapping) else None
            if service_code == "ConditionalCheckFailedException":
                raise DynamoDBConditionFailedError() from None
            codes = {
                "ValidationException": "dynamodb_invalid_request",
                "SerializationException": "dynamodb_invalid_request",
                "AccessDeniedException": "dynamodb_access_denied",
                "UnrecognizedClientException": "dynamodb_access_denied",
                "InvalidSignatureException": "dynamodb_access_denied",
                "ExpiredTokenException": "dynamodb_access_denied",
                "ResourceNotFoundException": "dynamodb_resource_not_found",
                "ProvisionedThroughputExceededException": "dynamodb_throttled",
                "ThrottlingException": "dynamodb_throttled",
                "RequestLimitExceeded": "dynamodb_throttled",
                "LimitExceededException": "dynamodb_throttled",
                "InternalServerError": "dynamodb_temporarily_unavailable",
                "ServiceUnavailable": "dynamodb_temporarily_unavailable",
                "ServiceUnavailableException": "dynamodb_temporarily_unavailable",
                "TransactionConflictException": "dynamodb_conflict",
                "ReplicatedWriteConflictException": "dynamodb_conflict",
            }
            code = (
                codes.get(service_code, "dynamodb_request_failed")
                if isinstance(service_code, str)
                else "dynamodb_request_failed"
            )
            raise DynamoDBError(code) from None
        except ParamValidationError:
            raise DynamoDBError("dynamodb_invalid_request") from None
        except (NoCredentialsError, PartialCredentialsError):
            raise DynamoDBError("dynamodb_credentials_unavailable") from None
        except BotoCoreError:
            raise DynamoDBError("dynamodb_transport_failed") from None
        except Exception:
            raise DynamoDBError("dynamodb_request_failed") from None
        if not isinstance(response, Mapping):
            raise DynamoDBError("dynamodb_invalid_response")
        return response


__all__ = ["DynamoDBApi", "DynamoDBError", "DynamoDBConditionFailedError", "QueryPage"]
