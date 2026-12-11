"""Schema-independent DynamoDB operations through an injected client."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, TypedDict

from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    ParamValidationError,
    PartialCredentialsError,
)

from email_reader.core.errors import (
    DynamoDBConditionFailedError,
    DynamoDBError,
)
from email_reader.dynamodb.attribute_codec import DynamoDBAttributeCodec

_LOGGER = logging.getLogger(__name__)

# Map known service codes to fixed diagnostics without retaining AWS messages.
_SERVICE_ERROR_CODES = {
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


class QueryPage(TypedDict):
    """A decoded scan or query page and its optional continuation key."""

    items: list[dict[str, Any]]
    last_evaluated_key: dict[str, Any] | None
    count: int
    scanned_count: int


class DynamoDBApi:
    """Build requests and decode responses without owning the table schema."""

    def __init__(self, client: Any) -> None:
        """Use the caller's low-level DynamoDB client for transport."""
        if client is None or any(
            not callable(getattr(client, operation, None))
            for operation in (
                "get_item",
                "put_item",
                "update_item",
                "delete_item",
                "query",
            )
        ):
            raise DynamoDBError("dynamodb_client_not_configured")
        self._client = client
        self._codec = DynamoDBAttributeCodec()

    def get_item(
        self,
        table_name: str,
        key: Mapping[str, Any],
        consistent_read: bool = True,
    ) -> dict[str, Any] | None:
        """Read one item with the requested consistency level."""
        self._boolean(consistent_read)
        response = self._execute(
            "get_item",
            {
                "TableName": self._string(table_name),
                "Key": self._codec.encode_key(key),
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
        """Write a complete item subject to an optional condition."""
        self._execute(
            "put_item",
            {
                "TableName": self._string(table_name),
                "Item": self._codec.encode(item),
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
        """Apply an update expression and return the updated item."""
        response = self._execute(
            "update_item",
            {
                "TableName": self._string(table_name),
                "Key": self._codec.encode_key(key),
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
        """Delete one item and return its previous attributes if present."""
        response = self._execute(
            "delete_item",
            {
                "TableName": self._string(table_name),
                "Key": self._codec.encode_key(key),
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
        """Read one page of a key-based query with optional filtering."""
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
            if (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or limit < 1
            ):
                raise DynamoDBError("dynamodb_invalid_request")
            parameters["Limit"] = limit
        if exclusive_start_key is not None:
            parameters["ExclusiveStartKey"] = self._codec.encode_key(
                exclusive_start_key
            )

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
            parameters["ProjectionExpression"] = self._string(
                projection_expression
            )
        if exclusive_start_key is not None:
            parameters["ExclusiveStartKey"] = self._codec.encode_key(
                exclusive_start_key
            )
        return self._read_page(self._execute("scan", parameters))

    def _read_page(self, response: Mapping[str, Any]) -> QueryPage:
        """Decode items, counts, and the cursor shared by queries and scans."""
        raw_items = response.get("Items", [])
        if not isinstance(raw_items, list):
            raise DynamoDBError("dynamodb_invalid_response")
        items = [self.deserialize_item(item) for item in raw_items]
        count = self._count(response.get("Count"))
        scanned_count = self._count(response.get("ScannedCount"))
        if count != len(items) or scanned_count < count:
            raise DynamoDBError("dynamodb_invalid_response")
        # A filtered page can be empty and still point to more results.
        cursor = response.get("LastEvaluatedKey")
        last_evaluated_key = (
            None
            if cursor is None or cursor == {}
            else self.deserialize_item(cursor)
        )
        return {
            "items": items,
            "last_evaluated_key": last_evaluated_key,
            "count": count,
            "scanned_count": scanned_count,
        }

    def deserialize_item(self, image: Mapping[str, Any]) -> dict[str, Any]:
        """Decode a low-level SDK AttributeValue image.

        Binary values use the SDK's bytes representation. A Lambda JSON stream
        decoder must decode base64 binary strings before calling this method.
        """
        return self._codec.decode(image)

    @staticmethod
    def _string(value: Any) -> str:
        """Validate a required string argument while preserving its value."""
        if not isinstance(value, str) or not value.strip():
            raise DynamoDBError("dynamodb_invalid_request")
        return value

    @staticmethod
    def _boolean(value: Any) -> None:
        """Require an actual boolean for SDK flags."""
        if not isinstance(value, bool):
            raise DynamoDBError("dynamodb_invalid_request")

    @staticmethod
    def _count(value: Any) -> int:
        """Validate a nonnegative count from the service."""
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise DynamoDBError("dynamodb_invalid_response")
        return value

    def _expressions(
        self,
        condition: str | None,
        names: Mapping[str, str] | None,
        values: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Build optional SDK arguments for conditions and placeholders."""
        parameters: dict[str, Any] = {}
        if condition is not None:
            parameters["ConditionExpression"] = self._string(condition)
        if names is not None:
            if not isinstance(names, Mapping) or not names:
                raise DynamoDBError("dynamodb_invalid_request")
            parameters["ExpressionAttributeNames"] = {
                self._string(name): self._string(value)
                for name, value in names.items()
            }
        if values is not None:
            parameters["ExpressionAttributeValues"] = self._codec.encode(
                values
            )
        return parameters

    def _response_item(
        self, response: Mapping[str, Any], field: str
    ) -> dict[str, Any] | None:
        """Decode an item field when the operation returned one."""
        return (
            self.deserialize_item(response[field])
            if field in response
            else None
        )

    def _execute(
        self, operation: str, parameters: dict[str, Any]
    ) -> Mapping[str, Any]:
        """Send a request and expose only recognized failure categories."""
        try:
            response = getattr(self._client, operation)(**parameters)
        except ClientError as error:
            payload = (
                error.response if isinstance(error.response, Mapping) else {}
            )
            details = payload.get("Error")
            service_code = (
                details.get("Code") if isinstance(details, Mapping) else None
            )
            if service_code == "ConditionalCheckFailedException":
                _LOGGER.debug(
                    "DynamoDB write condition failed [operation=%s]", operation
                )
                raise DynamoDBConditionFailedError() from None
            code = (
                _SERVICE_ERROR_CODES.get(
                    service_code, "dynamodb_request_failed"
                )
                if isinstance(service_code, str)
                else "dynamodb_request_failed"
            )
        except ParamValidationError:
            code = "dynamodb_invalid_request"
        except NoCredentialsError, PartialCredentialsError:
            code = "dynamodb_credentials_unavailable"
        except BotoCoreError:
            code = "dynamodb_transport_failed"
        except Exception:
            code = "dynamodb_request_failed"
        else:
            if isinstance(response, Mapping):
                _LOGGER.debug(
                    "DynamoDB request completed [operation=%s]", operation
                )
                return response
            code = "dynamodb_invalid_response"
        _LOGGER.warning(
            "DynamoDB request failed [operation=%s reason=%s]", operation, code
        )
        raise DynamoDBError(code) from None


__all__ = [
    "DynamoDBApi",
    "DynamoDBError",
    "DynamoDBConditionFailedError",
    "QueryPage",
]
