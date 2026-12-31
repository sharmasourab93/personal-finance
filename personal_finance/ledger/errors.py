"""Turn any error into a fixed code that is safe to log."""

import re
from dataclasses import dataclass
from pathlib import Path
from traceback import extract_tb

from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

from ledger.storage.aurora import AuroraStartupError, transient_reason

_ACCESS = {
    "AccessDenied",
    "AccessDeniedException",
    "ExpiredToken",
    "ExpiredTokenException",
    "ForbiddenException",
    "InvalidSecretException",
    "SecretsErrorException",
    "UnrecognizedClientException",
}
# A lock, a deadlock or a cancelled statement. Trying again can help.
_BUSY_STATES = {"40001", "40P01", "55P03", "57014"}


class LedgerError(RuntimeError):
    """A known problem. Its text is a fixed code without private values."""


class RunLost(LedgerError):
    """A newer start has taken over this run."""


class StartOver(LedgerError):
    """An earlier stage missed something, so the resumed run repeats all."""


@dataclass(frozen=True, slots=True)
class Failure:
    code: str
    can_retry: bool = False


def describe(error: BaseException) -> Failure:
    """Never use the text of an unknown error, because it can hold data."""
    if isinstance(error, LedgerError):
        return Failure(str(error))
    if isinstance(error, AuroraStartupError):
        # Its codes are fixed. Only an unavailable database can recover.
        return Failure(str(error), str(error).endswith("unavailable"))
    if isinstance(error, NoCredentialsError):
        return Failure("access_denied")
    if isinstance(error, ClientError):
        code = error.response["Error"]["Code"]
        if code in _ACCESS:
            return Failure("access_denied")
        state = re.search(
            r"SQLState: ([0-9A-Z]{5})",
            error.response["Error"].get("Message", ""),
        )
        if state:
            return _database_failure(state[1])
    if isinstance(error, (ClientError, BotoCoreError)):
        reason = transient_reason(error)
        if reason is None:
            return Failure("database_request_failed")
        if "Timeout" in reason:
            return Failure("database_timeout", can_retry=True)
        return Failure("database_unavailable", can_retry=True)
    if isinstance(error, MemoryError):
        return Failure("out_of_memory")
    return Failure("unexpected_error")


def _database_failure(state: str) -> Failure:
    if state in _BUSY_STATES:
        return Failure("database_busy", can_retry=True)
    if state in ("28000", "28P01"):
        # The database refused the user name or the password.
        return Failure("login_failed")
    if state == "42501":
        return Failure("access_denied")
    if state.startswith("23"):
        return Failure("database_rule_broken")
    return Failure(f"database_error_{state.lower()}")


def location(error: BaseException) -> str:
    """The last line of this package that ran, without any values."""
    folder = Path(__file__).parent
    for frame in reversed(extract_tb(error.__traceback__)):
        path = Path(frame.filename)
        if path.is_relative_to(folder):
            return f"{path.relative_to(folder).as_posix()}:{frame.lineno}"
    return "unknown"
