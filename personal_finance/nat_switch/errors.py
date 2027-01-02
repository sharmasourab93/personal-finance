"""One error with a fixed reason. AWS texts can hold identifiers, so none is kept."""

from botocore.exceptions import BotoCoreError, ClientError

_DENIED = {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"}
_PASSES_BY_ITSELF = {
    "InternalError",
    "InternalFailure",
    "RequestLimitExceeded",
    "ServiceUnavailable",
    "ServiceUnavailableException",
    "Throttling",
    "ThrottlingException",
}


class SwitchError(RuntimeError):
    """The NAT could not be switched. The text is a reason of docs/monitoring.md."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def describe(error: Exception) -> str:
    """Return the fixed reason of any error."""
    if isinstance(error, SwitchError):
        return error.reason
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code", "")
        if code in _DENIED:
            return "access_denied"
        if code in _PASSES_BY_ITSELF:
            return "aws_unavailable"
        return "aws_request_failed"
    # Mostly a timeout or a lost connection, after the retries of the SDK.
    if isinstance(error, BotoCoreError):
        return "aws_unavailable"
    return "unexpected_error"
