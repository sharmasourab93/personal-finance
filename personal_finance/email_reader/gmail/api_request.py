"""Send Gmail API requests with bounded retries and safe error codes.

Nothing here logs or raises what Gmail returned, because it can be private.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from email_reader.core.errors import EmailReaderError, GmailReaderError

logger = logging.getLogger(__name__)

_MAX_RETRIES = 3
_TEMPORARY_ERROR = "gmail_temporarily_unavailable"
_ERROR_BY_STATUS = {
    401: "gmail_unauthorized",
    403: "gmail_access_denied_or_rate_limited",
    429: _TEMPORARY_ERROR,
}
_DENIED_REASONS = ("forbidden", "insufficientPermissions", "domainPolicy")
_RATE_LIMIT_REASONS = ("userRateLimitExceeded", "rateLimitExceeded")


class _RetryLoggingTransport:
    """Forward SDK attempts to the original authenticated HTTP transport."""

    def __init__(self, transport: Any, operation: str) -> None:
        self._transport = transport
        self._operation = operation
        self._attempts = 0

    def request(self, *args: Any, **kwargs: Any) -> Any:
        """Log an actual retry without inspecting the request or response."""
        self._attempts += 1
        if self._attempts > 1:
            logger.warning(
                "Retrying Gmail API request [operation=%s retry=%d max_retries=%d]",
                self._operation,
                self._attempts - 1,
                _MAX_RETRIES,
            )
        return self._transport.request(*args, **kwargs)


def execute(
    operation: str,
    build_request: Callable[[], Any],
    *,
    missing_code: str,
) -> dict[str, Any]:
    """Build and send one request, and return its response.

    The request is built here so that a failed sign-in is reported in the same
    way. missing_code is the error for something that Gmail does not have.
    """
    logger.debug("Gmail API request started [operation=%s]", operation)
    try:
        response = _send(build_request(), operation)
    except EmailReaderError:
        logger.warning("Gmail API request failed [operation=%s]", operation)
        raise
    except Exception as error:
        code = _failure_code(error, missing_code)
        logger.warning(
            "Gmail API request failed [operation=%s reason=%s]",
            operation,
            code,
        )
        raise GmailReaderError(code) from None
    if not isinstance(response, dict):
        logger.warning(
            "Gmail API response rejected [operation=%s reason=invalid_gmail_response]",
            operation,
        )
        raise GmailReaderError("invalid_gmail_response")
    logger.debug("Gmail API request completed [operation=%s]", operation)
    return response


def required_string(value: Any) -> str:
    """Require a nonempty string from the Gmail response."""
    if not isinstance(value, str) or not value:
        raise GmailReaderError("invalid_gmail_response")
    return value


def _send(request: Any, operation: str) -> Any:
    """Observe SDK retries while leaving the SDK in charge of backoff."""
    try:
        from googleapiclient.http import HttpRequest
    except ImportError:
        # Injected clients can be used without the Google SDK installed.
        pass
    else:
        if type(request) is HttpRequest and request.http is not None:
            return request.execute(
                http=_RetryLoggingTransport(request.http, operation),
                num_retries=_MAX_RETRIES,
            )
    return request.execute(num_retries=_MAX_RETRIES)


def _failure_code(error: Exception, missing_code: str) -> str:
    """Classify SDK failures without retaining provider details."""
    if type(error).__name__ == "RefreshError":
        return "oauth_refresh_failed"
    status: Any = getattr(getattr(error, "resp", None), "status", None)
    if status == 403:
        reasons = _known_reasons(error)
        if any(reason in _DENIED_REASONS for reason in reasons):
            return "gmail_access_denied"
        if any(reason in _RATE_LIMIT_REASONS for reason in reasons):
            return "gmail_rate_limited"
    if status == 404:
        return missing_code
    if isinstance(status, int) and status >= 500:
        return _TEMPORARY_ERROR
    try:
        return _ERROR_BY_STATUS.get(status, "gmail_request_failed")
    except TypeError:
        return "gmail_request_failed"


def _known_reasons(error: Exception) -> list[Any]:
    """Read the SDK's short reasons. Never log the provider response."""
    details = getattr(error, "error_details", None)
    if not isinstance(details, list):
        return []
    return [
        item.get("reason") for item in details if isinstance(item, Mapping)
    ]
