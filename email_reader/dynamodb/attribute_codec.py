"""Translate between native values and low-level DynamoDB attributes."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

from email_reader.core.errors import DynamoDBError

_DESERIALIZER = TypeDeserializer()


class DynamoDBAttributeCodec:
    """Validate attributes at the SDK boundary and preserve native types."""

    def __init__(self) -> None:
        """Use the SDK codecs for numeric, binary, and container types."""
        self._serializer = TypeSerializer()

    def decode(self, image: Mapping[str, Any]) -> dict[str, Any]:
        """Decode an item and classify malformed attribute values."""
        if not isinstance(image, Mapping) or any(
            not isinstance(name, str) or not name for name in image
        ):
            raise DynamoDBError("dynamodb_invalid_response")
        try:
            for value in image.values():
                _validate_attribute(value)
            return {
                name: _DESERIALIZER.deserialize(dict(value))
                for name, value in image.items()
            }
        except DynamoDBError:
            raise
        except Exception:
            raise DynamoDBError("dynamodb_invalid_response") from None

    def encode(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Encode item fields or expression values for a write request."""
        if (
            not isinstance(values, Mapping)
            or not values
            or any(not isinstance(name, str) or not name for name in values)
        ):
            raise DynamoDBError("dynamodb_invalid_request")
        try:
            encoded = {
                name: self._serializer.serialize(value)
                for name, value in values.items()
            }
            for value in encoded.values():
                _validate_attribute(value)
            return encoded
        except Exception:
            raise DynamoDBError("dynamodb_serialization_failed") from None

    def encode_key(self, key: Mapping[str, Any]) -> dict[str, Any]:
        """Encode a key with nonempty string, binary, or numeric fields."""
        encoded = self.encode(key)
        for attribute in encoded.values():
            kind, value = next(iter(attribute.items()))
            if kind not in {"S", "N", "B"} or (
                kind in {"S", "B"} and not value
            ):
                raise DynamoDBError("dynamodb_invalid_request")
        return encoded


def _validate_attribute(attribute: Any) -> None:
    """Require a recognized tag and a valid payload for that tag."""
    if not _is_attribute(attribute):
        raise DynamoDBError("dynamodb_invalid_response")


def _is_attribute(value: Any) -> bool:
    """Dispatch a single tagged wire value to its payload validator."""
    if not isinstance(value, Mapping) or len(value) != 1:
        return False
    tag, payload = next(iter(value.items()))
    validate = _ATTRIBUTE_VALIDATORS.get(tag)
    return validate is not None and validate(payload)


def _is_string(value: Any) -> bool:
    """Accept a DynamoDB string payload, including an empty string."""
    return isinstance(value, str)


def _is_number(value: Any) -> bool:
    """Require a finite number accepted by the SDK's decimal context."""
    return (
        _is_string(value)
        and _DESERIALIZER.deserialize({"N": value}).is_finite()
    )


def _is_binary(value: Any) -> bool:
    """Accept the binary payload types used by the low-level SDK."""
    return isinstance(value, (bytes, bytearray))


def _is_map(value: Any) -> bool:
    """Check map field names before validating each nested attribute."""
    return (
        isinstance(value, Mapping)
        and all(isinstance(name, str) and bool(name) for name in value)
        and all(_is_attribute(child) for child in value.values())
    )


def _is_set(value: Any, validate: Callable[[Any], bool]) -> bool:
    """Require a nonempty list of payloads of the same scalar type."""
    return (
        isinstance(value, list)
        and bool(value)
        and all(validate(member) for member in value)
    )


# Maps and lists carry tagged attributes. Sets carry scalar payloads.
_ATTRIBUTE_VALIDATORS: Final[Mapping[str, Callable[[Any], bool]]] = {
    "S": _is_string,
    "N": _is_number,
    "B": _is_binary,
    "BOOL": lambda value: isinstance(value, bool),
    "NULL": lambda value: value is True,
    "M": _is_map,
    "L": lambda value: isinstance(value, list)
    and all(map(_is_attribute, value)),
    "SS": lambda value: _is_set(value, _is_string),
    "NS": lambda value: _is_set(value, _is_number),
    "BS": lambda value: _is_set(value, _is_binary),
}
