"""Log failures at processing boundaries using safe operational fields."""

from collections.abc import Iterator
from contextlib import contextmanager
from logging import Logger

from email_reader.core.errors import EmailReaderError


@contextmanager
def log_stage_failure(
    logger: Logger, stage: str, **fields: str | int | bool
) -> Iterator[None]:
    """Log the failing stage and preserve the caller's error handling."""
    try:
        yield
    except Exception as error:
        reason = (
            error.code
            if isinstance(error, EmailReaderError)
            else "unexpected_error"
        )
        logger.warning(
            "Email reader stage failed",
            extra={
                **fields,
                "event": "stage_failed",
                "stage": stage,
                "reason": reason,
            },
        )
        raise
