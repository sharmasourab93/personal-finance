"""Validate Gmail metadata and shape flat responses for callers."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from functools import partial, wraps
from inspect import signature
from typing import Any, Literal, ParamSpec, TypedDict, overload

from email_reader.core.errors import EmailReaderError

ResponseMethod = Literal["get_message", "get_list"]
_P = ParamSpec("_P")


class FlatMessageResponse(TypedDict):
    """Metadata fields exposed by the single-message and list methods."""

    method: ResponseMethod
    processed_timestamp: str
    user_id: str
    connection_id: str
    label: str
    message_id: str
    thread_id: str
    gmail_history_id: str
    received_at_utc: str
    received_at_local: str
    internal_date_ms: int
    sender: str
    recipient: str
    subject: str
    header_date: str
    rfc_message_id: str
    label_ids: list[str]
    estimated_size_bytes: int | None
    is_read: bool
    has_attachments: bool


def _context_value(value: Any) -> str:
    """Require a nonblank value from the caller's bound arguments."""
    if not isinstance(value, str) or not value.strip():
        raise EmailReaderError("invalid_response_context")
    return value


def _message_identifier(value: Any) -> str:
    """Require a nonblank identifier from the provider response."""
    if not isinstance(value, str) or not value.strip():
        raise EmailReaderError("invalid_gmail_response")
    return value


def _received_times(raw_timestamp: Any) -> tuple[int, str, str]:
    """Read epoch milliseconds and format UTC and local timestamps."""
    if isinstance(raw_timestamp, bool) or not isinstance(
        raw_timestamp, (str, int)
    ):
        raise EmailReaderError("invalid_message_timestamp")
    try:
        milliseconds = int(raw_timestamp)
        received = datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc)
        return (
            milliseconds,
            received.isoformat(timespec="milliseconds"),
            received.astimezone().isoformat(timespec="milliseconds"),
        )
    except TypeError, ValueError, OverflowError, OSError:
        raise EmailReaderError("invalid_message_timestamp") from None


def _headers_by_name(payload: Any) -> dict[str, str]:
    """Validate the projected headers and normalize their names."""
    if not isinstance(payload, dict) or not isinstance(
        payload.get("headers"), list
    ):
        raise EmailReaderError("invalid_gmail_response")
    headers: dict[str, str] = {}
    for header in payload["headers"]:
        if (
            not isinstance(header, dict)
            or not isinstance(header.get("name"), str)
            or not header["name"].strip()
            or not isinstance(header.get("value"), str)
        ):
            raise EmailReaderError("invalid_gmail_response")
        headers[header["name"].lower()] = header["value"]
    return headers


def _format_message_response(
    message: dict[str, Any],
    *,
    method: ResponseMethod,
    processed_timestamp: str,
    user_id: str,
    connection_id: str,
    label: str,
) -> FlatMessageResponse:
    """Validate metadata and export only the agreed response fields."""
    if not isinstance(message, dict):
        raise EmailReaderError("invalid_gmail_response")
    message_id = _message_identifier(message.get("id"))
    thread_id = _message_identifier(message.get("threadId"))
    history_id = _message_identifier(message.get("historyId"))
    label_ids = message.get("labelIds")
    if not isinstance(label_ids, list) or any(
        not isinstance(value, str) or not value.strip() for value in label_ids
    ):
        raise EmailReaderError("invalid_gmail_response")
    has_attachments = message.get("has_attachments")
    if not isinstance(has_attachments, bool):
        raise EmailReaderError("invalid_gmail_response")
    size = message.get("sizeEstimate")
    if size is not None and (
        isinstance(size, bool) or not isinstance(size, int) or size < 0
    ):
        raise EmailReaderError("invalid_gmail_response")

    internal_date_ms, received_at_utc, received_at_local = _received_times(
        message.get("internalDate")
    )
    headers = _headers_by_name(message.get("payload"))

    return {
        "method": method,
        "processed_timestamp": processed_timestamp,
        "user_id": user_id,
        "connection_id": connection_id,
        "label": label,
        "message_id": message_id,
        "thread_id": thread_id,
        "gmail_history_id": history_id,
        "received_at_utc": received_at_utc,
        "received_at_local": received_at_local,
        "internal_date_ms": internal_date_ms,
        "sender": headers.get("from", ""),
        "recipient": headers.get("to", ""),
        "subject": headers.get("subject", ""),
        "header_date": headers.get("date", ""),
        "rfc_message_id": headers.get("message-id", ""),
        "label_ids": list(label_ids),
        "estimated_size_bytes": size,
        "is_read": "UNREAD" not in label_ids,
        "has_attachments": has_attachments,
    }


@overload
def flat_message_response(
    method: Literal["get_message"],
) -> Callable[
    [Callable[_P, dict[str, Any]]], Callable[_P, FlatMessageResponse]
]:
    """Type the decorator for one message response."""
    ...


@overload
def flat_message_response(
    method: Literal["get_list"],
) -> Callable[
    [Callable[_P, list[dict[str, Any]]]],
    Callable[_P, list[FlatMessageResponse]],
]:
    """Type the decorator for a list of message responses."""
    ...


def flat_message_response(
    method: ResponseMethod,
) -> Callable[[Callable[_P, Any]], Callable[_P, Any]]:
    """Decorate one-message or list methods with the same flat metadata schema.

    Wrapped methods must declare connection_id, label and user_id parameters.
    The wrapper applies their defaults before validating context. Each raw
    record must include a has_attachments boolean supplied by the reader.
    """
    if not isinstance(method, str) or method not in {
        "get_message",
        "get_list",
    }:
        raise EmailReaderError("invalid_response_method")

    def decorate(function: Callable[_P, Any]) -> Callable[_P, Any]:
        """Bind the original method signature to preserve context defaults."""
        call_signature = signature(function)

        @wraps(function)
        def wrapped(
            *args: _P.args, **kwargs: _P.kwargs
        ) -> FlatMessageResponse | list[FlatMessageResponse]:
            """Call the reader once and format each result record."""
            try:
                arguments = call_signature.bind(*args, **kwargs)
                arguments.apply_defaults()
            except TypeError:
                raise EmailReaderError("invalid_response_context") from None
            connection_id = _context_value(
                arguments.arguments.get("connection_id")
            )
            label = _context_value(arguments.arguments.get("label"))
            user_id = _context_value(arguments.arguments.get("user_id"))

            raw = function(*args, **kwargs)
            processed_timestamp = datetime.now(timezone.utc).isoformat(
                timespec="milliseconds"
            )
            format_message = partial(
                _format_message_response,
                method=method,
                processed_timestamp=processed_timestamp,
                user_id=user_id,
                connection_id=connection_id,
                label=label,
            )
            if method == "get_message":
                return format_message(raw)
            if not isinstance(raw, list):
                raise EmailReaderError("invalid_gmail_response")
            return [format_message(message) for message in raw]

        return wrapped

    return decorate


__all__ = ["FlatMessageResponse", "ResponseMethod", "flat_message_response"]
