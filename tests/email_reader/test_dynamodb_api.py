"""Unit tests for the low-level DynamoDB adapter."""

from decimal import Decimal

import boto3
import pytest
from botocore.exceptions import (
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
    ParamValidationError,
    PartialCredentialsError,
)
from botocore.stub import Stubber

from aws_mocks import aws_client
from email_reader.core.errors import (
    DynamoDBConditionFailedError,
    DynamoDBError,
)
from email_reader.dynamodb import DynamoDBApi

_TABLE = "SyntheticEmail"
_KEY = {"pk": "synthetic", "sk": Decimal("5")}
_WIRE_KEY = {"pk": {"S": "synthetic"}, "sk": {"N": "5"}}
_ITEM = {**_KEY, "amount": Decimal("7.25")}
_WIRE_ITEM = {**_WIRE_KEY, "amount": {"N": "7.25"}}
_SECRET = "synthetic-sensitive-dynamodb-value"


@pytest.fixture
def wire_db():
    client = boto3.client(
        "dynamodb",
        region_name="us-east-1",
        aws_access_key_id="offline",
        aws_secret_access_key="offline",
    )
    try:
        with Stubber(client) as stubber:
            yield DynamoDBApi(client), stubber
            stubber.assert_no_pending_responses()
    finally:
        client.close()


@pytest.fixture
def fake_db():
    client = aws_client("dynamodb")
    return DynamoDBApi(client), client


def test_get_encodes_composite_key_decodes_item_and_handles_absence(wire_db):
    api, stub = wire_db
    stub.add_response(
        "get_item",
        {"Item": _WIRE_ITEM},
        {"TableName": _TABLE, "Key": _WIRE_KEY, "ConsistentRead": True},
    )
    stub.add_response(
        "get_item",
        {},
        {"TableName": _TABLE, "Key": _WIRE_KEY, "ConsistentRead": False},
    )

    result = api.get_item(_TABLE, _KEY)
    assert result == _ITEM
    assert isinstance(result["amount"], Decimal)
    assert api.get_item(_TABLE, _KEY, consistent_read=False) is None


def test_writes_preserve_condition_aliases_and_return_value_modes(wire_db):
    api, stub = wire_db
    condition = "#a = :value"
    names = {"#a": "amount"}
    values = {":value": Decimal("7.25")}
    conditions = {
        "ConditionExpression": condition,
        "ExpressionAttributeNames": names,
        "ExpressionAttributeValues": {":value": {"N": "7.25"}},
    }
    arguments = {
        "condition_expression": condition,
        "expression_attribute_names": names,
        "expression_attribute_values": values,
    }
    stub.add_response(
        "put_item", {}, {"TableName": _TABLE, "Item": _WIRE_ITEM, **conditions}
    )
    stub.add_response(
        "update_item",
        {"Attributes": _WIRE_ITEM},
        {
            "TableName": _TABLE,
            "Key": _WIRE_KEY,
            "UpdateExpression": "SET #a = :value",
            "ReturnValues": "ALL_NEW",
            **conditions,
        },
    )
    stub.add_response(
        "delete_item",
        {"Attributes": _WIRE_ITEM},
        {
            "TableName": _TABLE,
            "Key": _WIRE_KEY,
            "ReturnValues": "ALL_OLD",
            **conditions,
        },
    )

    assert api.put_item(_TABLE, _ITEM, **arguments) is None
    assert (
        api.update_item(_TABLE, _KEY, "SET #a = :value", **arguments) == _ITEM
    )
    assert api.delete_item(_TABLE, _KEY, **arguments) == _ITEM


@pytest.mark.parametrize("operation", ["update_item", "delete_item"])
def test_write_with_omitted_attributes_returns_none(fake_db, operation):
    api, client = fake_db
    getattr(client, operation).return_value = {}
    extra_arguments = ("SET #a = :n",) if operation == "update_item" else ()

    assert getattr(api, operation)(_TABLE, _KEY, *extra_arguments) is None
    assert getattr(client, operation).call_count == 1


def test_query_preserves_parameters_and_decodes_page_with_cursor(wire_db):
    api, stub = wire_db
    stub.add_response(
        "query",
        {
            "Items": [_WIRE_ITEM],
            "Count": 1,
            "ScannedCount": 5,
            "LastEvaluatedKey": _WIRE_KEY,
        },
        {
            "TableName": _TABLE,
            "KeyConditionExpression": "#pk = :pk",
            "ConsistentRead": True,
            "ScanIndexForward": False,
            "ExpressionAttributeNames": {"#pk": "pk"},
            "ExpressionAttributeValues": {":pk": {"S": "synthetic"}},
            "FilterExpression": "attribute_exists(amount)",
            "ProjectionExpression": "amount, pk, sk",
            "IndexName": "Index",
            "Limit": 5,
            "ExclusiveStartKey": _WIRE_KEY,
        },
    )

    assert api.query(
        _TABLE,
        "#pk = :pk",
        consistent_read=True,
        scan_index_forward=False,
        expression_attribute_names={"#pk": "pk"},
        expression_attribute_values={":pk": "synthetic"},
        filter_expression="attribute_exists(amount)",
        projection_expression="amount, pk, sk",
        index_name="Index",
        limit=5,
        exclusive_start_key=_KEY,
    ) == {
        "items": [_ITEM],
        "last_evaluated_key": _KEY,
        "count": 1,
        "scanned_count": 5,
    }


def test_scan_does_not_drop_cursor_on_empty_page(wire_db):
    api, stub = wire_db
    stub.add_response(
        "scan",
        {
            "Items": [],
            "Count": 0,
            "ScannedCount": 4,
            "LastEvaluatedKey": _WIRE_KEY,
        },
        {
            "TableName": _TABLE,
            "ProjectionExpression": "#a",
            "ExpressionAttributeNames": {"#a": "amount"},
            "ExclusiveStartKey": _WIRE_KEY,
        },
    )
    stub.add_response(
        "scan",
        {"Count": 0, "ScannedCount": 0, "LastEvaluatedKey": {}},
        {"TableName": _TABLE},
    )

    assert api.scan(
        _TABLE,
        projection_expression="#a",
        expression_attribute_names={"#a": "amount"},
        exclusive_start_key=_KEY,
    ) == {
        "items": [],
        "last_evaluated_key": _KEY,
        "count": 0,
        "scanned_count": 4,
    }
    assert api.scan(_TABLE) == {
        "items": [],
        "last_evaluated_key": None,
        "count": 0,
        "scanned_count": 0,
    }


@pytest.mark.parametrize("operation", ["query", "scan"])
@pytest.mark.parametrize(
    "invalid",
    [
        {"Items": {}},
        {"Items": [None], "Count": 1, "ScannedCount": 1},
        {"Count": None},
        {"Count": True},
        {"ScannedCount": -1},
        {"ScannedCount": "0"},
        {"Items": [_WIRE_ITEM], "Count": 0, "ScannedCount": 1},
        {"Items": [_WIRE_ITEM], "Count": 1, "ScannedCount": 0},
        {"LastEvaluatedKey": "invalid-cursor"},
    ],
)
def test_malformed_page_is_rejected(fake_db, operation, invalid):
    api, client = fake_db
    getattr(client, operation).return_value = {
        "Count": 0,
        "ScannedCount": 0,
        **invalid,
    }
    extra_arguments = ("pk = :pk",) if operation == "query" else ()

    with pytest.raises(DynamoDBError) as caught:
        getattr(api, operation)(_TABLE, *extra_arguments)

    assert caught.value.code == "dynamodb_invalid_response"


@pytest.mark.parametrize(
    ("operation", "args", "kwargs"),
    [
        ("get_item", (_TABLE, _KEY), {"consistent_read": "true"}),
        ("get_item", ("", _KEY), {}),
        ("get_item", (_TABLE, {"pk": ""}), {}),
        ("put_item", (_TABLE, _ITEM), {"condition_expression": " "}),
        ("put_item", (_TABLE, _ITEM), {"expression_attribute_names": {}}),
        (
            "put_item",
            (_TABLE, _ITEM),
            {"expression_attribute_names": {"#x": ""}},
        ),
        ("update_item", (_TABLE, _KEY, ""), {}),
        ("delete_item", (_TABLE, _KEY), {"expression_attribute_values": []}),
        ("query", (_TABLE, "x"), {"scan_index_forward": 1}),
        ("query", (_TABLE, "x"), {"consistent_read": 1}),
        ("query", (_TABLE, "x"), {"limit": True}),
        ("query", (_TABLE, "x"), {"limit": 0}),
        ("query", (_TABLE, "x"), {"limit": 1.5}),
        ("query", (_TABLE, "x"), {"index_name": ""}),
        ("query", (_TABLE, "x"), {"projection_expression": ""}),
        ("scan", (_TABLE,), {"projection_expression": ""}),
        ("scan", (_TABLE,), {"exclusive_start_key": {"pk": ""}}),
    ],
)
def test_invalid_request_does_not_call_sdk(fake_db, operation, args, kwargs):
    api, client = fake_db

    with pytest.raises(DynamoDBError) as caught:
        getattr(api, operation)(*args, **kwargs)

    assert caught.value.code == "dynamodb_invalid_request"
    assert client.mock_calls == []


@pytest.mark.parametrize("invalid_client", [None, object()])
def test_constructor_requires_client_operations(invalid_client):
    with pytest.raises(DynamoDBError) as caught:
        DynamoDBApi(invalid_client)

    assert caught.value.code == "dynamodb_client_not_configured"


@pytest.mark.parametrize(
    ("wire_code", "expected"),
    [
        ("ValidationException", "dynamodb_invalid_request"),
        ("SerializationException", "dynamodb_invalid_request"),
        ("AccessDeniedException", "dynamodb_access_denied"),
        ("UnrecognizedClientException", "dynamodb_access_denied"),
        ("InvalidSignatureException", "dynamodb_access_denied"),
        ("ExpiredTokenException", "dynamodb_access_denied"),
        ("ResourceNotFoundException", "dynamodb_resource_not_found"),
        ("ProvisionedThroughputExceededException", "dynamodb_throttled"),
        ("ThrottlingException", "dynamodb_throttled"),
        ("RequestLimitExceeded", "dynamodb_throttled"),
        ("LimitExceededException", "dynamodb_throttled"),
        ("InternalServerError", "dynamodb_temporarily_unavailable"),
        ("ServiceUnavailable", "dynamodb_temporarily_unavailable"),
        ("ServiceUnavailableException", "dynamodb_temporarily_unavailable"),
        ("TransactionConflictException", "dynamodb_conflict"),
        ("ReplicatedWriteConflictException", "dynamodb_conflict"),
        (_SECRET, "dynamodb_request_failed"),
    ],
)
def test_service_errors_use_fixed_codes_and_redacted_logs(
    fake_db, caplog, wire_code, expected
):
    api, client = fake_db
    client.get_item.side_effect = ClientError(
        {"Error": {"Code": wire_code, "Message": _SECRET}}, "GetItem"
    )

    with pytest.raises(DynamoDBError) as caught:
        api.get_item(_TABLE, {"pk": _SECRET})

    assert caught.value.code == expected
    assert expected in caplog.text
    assert _SECRET not in str(caught.value)
    assert _SECRET not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_conditional_failure_retains_distinct_exception(wire_db, caplog):
    api, stub = wire_db
    caplog.set_level("DEBUG", logger="email_reader.dynamodb.dynamodb_api")
    stub.add_client_error(
        "put_item",
        service_error_code="ConditionalCheckFailedException",
        service_message=_SECRET,
    )

    with pytest.raises(DynamoDBConditionFailedError) as caught:
        api.put_item(_TABLE, _ITEM)

    assert caught.value.code == "dynamodb_condition_failed"
    assert any(
        record.levelname == "DEBUG"
        and "condition failed" in record.getMessage()
        for record in caplog.records
        if record.name == "email_reader.dynamodb.dynamodb_api"
    )
    assert _SECRET not in str(caught.value)
    assert _SECRET not in caplog.text


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (NoCredentialsError(), "dynamodb_credentials_unavailable"),
        (
            PartialCredentialsError(provider=_SECRET, cred_var=_SECRET),
            "dynamodb_credentials_unavailable",
        ),
        (ParamValidationError(report=_SECRET), "dynamodb_invalid_request"),
        (
            EndpointConnectionError(endpoint_url="https://" + _SECRET),
            "dynamodb_transport_failed",
        ),
        (RuntimeError(_SECRET), "dynamodb_request_failed"),
    ],
)
def test_client_errors_are_classified_without_raw_exception(
    fake_db, error, expected
):
    api, client = fake_db
    client.get_item.side_effect = error

    with pytest.raises(DynamoDBError) as caught:
        api.get_item(_TABLE, _KEY)

    assert caught.value.code == expected
    assert _SECRET not in str(caught.value)


@pytest.mark.parametrize(
    "response", [None, [], {"Item": None}, {"Item": {"pk": {"BOOL": 1}}}]
)
def test_malformed_item_response_is_not_treated_as_missing(fake_db, response):
    api, client = fake_db
    client.get_item.return_value = response

    with pytest.raises(DynamoDBError) as caught:
        api.get_item(_TABLE, _KEY)

    assert caught.value.code == "dynamodb_invalid_response"
