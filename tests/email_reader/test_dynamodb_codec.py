"""Tests for the DynamoDB AttributeValue boundary."""

from decimal import Decimal

import pytest
from boto3.dynamodb.types import Binary

from email_reader.core.errors import DynamoDBError
from email_reader.dynamodb.attribute_codec import DynamoDBAttributeCodec


@pytest.fixture
def codec():
    return DynamoDBAttributeCodec()


@pytest.mark.parametrize(
    ("native", "wire"),
    [
        ("", {"S": ""}),
        (Decimal("-2.75"), {"N": "-2.75"}),
        (b"binary", {"B": b"binary"}),
        (True, {"BOOL": True}),
        (False, {"BOOL": False}),
        (None, {"NULL": True}),
        ([], {"L": []}),
        ({}, {"M": {}}),
        ({"word"}, {"SS": ["word"]}),
        ({Decimal("125.25")}, {"NS": ["125.25"]}),
        ({b"set member"}, {"BS": [b"set member"]}),
        (
            ["", Decimal("5"), {"items": [False, None, Binary(b"raw")]}],
            {
                "L": [
                    {"S": ""},
                    {"N": "5"},
                    {
                        "M": {
                            "items": {
                                "L": [
                                    {"BOOL": False},
                                    {"NULL": True},
                                    {"B": b"raw"},
                                ]
                            }
                        }
                    },
                ]
            },
        ),
    ],
    ids=[
        "empty-string",
        "decimal",
        "binary",
        "true",
        "false",
        "null",
        "empty-list",
        "empty-map",
        "string-set",
        "number-set",
        "binary-set",
        "nested",
    ],
)
def test_supported_payloads_encode_and_decode_exact_wire_values(
    codec, native, wire
):
    assert codec.encode({"field": native}) == {"field": wire}
    assert codec.decode({"field": wire}) == {"field": native}


def test_deserializer_accepts_sdk_bytearray_and_empty_item(codec):
    decoded = codec.decode({"value": {"B": bytearray(b"payload")}})
    assert bytes(decoded["value"].value) == b"payload"
    assert codec.decode({}) == {}


@pytest.mark.parametrize(
    "attribute",
    [
        None,
        {},
        {"S": "text", "N": "1"},
        {"other": "value"},
        {"S": 42},
        {"N": "NaN"},
        {"N": "Infinity"},
        {"N": "1e10000"},
        {"B": "looks-like-base64"},
        {"BOOL": 1},
        {"NULL": False},
        {"M": {"": {"S": "value"}}},
        {"M": []},
        {"L": ({"S": "tuple"},)},
        {"L": [{"N": "not-a-number"}]},
        {"SS": []},
        {"SS": ["valid", 2]},
        {"NS": [1]},
        {"BS": ["not-bytes"]},
    ],
)
def test_malformed_wire_payload_is_sanitized(codec, attribute):
    with pytest.raises(DynamoDBError) as caught:
        codec.decode({"field": attribute})

    assert caught.value.code == "dynamodb_invalid_response"
    assert "not-a-number" not in str(caught.value)
    assert "looks-like-base64" not in str(caught.value)


@pytest.mark.parametrize(
    "image", [None, [], {"": {"S": "value"}}, {1: {"N": "0"}}]
)
def test_malformed_top_level_response_is_invalid(codec, image):
    with pytest.raises(DynamoDBError) as caught:
        codec.decode(image)

    assert caught.value.code == "dynamodb_invalid_response"


@pytest.mark.parametrize(
    "value", [set(), 1.25, Decimal("NaN"), {"": "value"}, object()]
)
def test_unsupported_native_value_is_a_serialization_failure(codec, value):
    with pytest.raises(DynamoDBError) as caught:
        codec.encode({"field": value})

    assert caught.value.code == "dynamodb_serialization_failed"


@pytest.mark.parametrize("item", [None, {}, [], {1: "value"}, {"": "value"}])
def test_invalid_native_item_is_distinct_from_unserializable_value(
    codec, item
):
    with pytest.raises(DynamoDBError) as caught:
        codec.encode(item)

    assert caught.value.code == "dynamodb_invalid_request"


@pytest.mark.parametrize(
    "value", ["", b"", {"set member"}, True, None, ["list"]]
)
def test_key_requires_a_nonempty_scalar(codec, value):
    with pytest.raises(DynamoDBError) as caught:
        codec.encode_key({"pk": value})

    assert caught.value.code == "dynamodb_invalid_request"


def test_key_supports_string_binary_and_exact_numeric_fields(codec):
    assert codec.encode_key(
        {"text": "partition", "binary": b"raw", "number": Decimal("0.75")}
    ) == {
        "text": {"S": "partition"},
        "binary": {"B": b"raw"},
        "number": {"N": "0.75"},
    }
