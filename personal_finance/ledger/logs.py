"""Write one JSON line for each event.

Only counts, fixed codes, durations and the numbers of runs and rules belong
in a log. Never add a description, an amount, a name or a source key.
"""

import json
import logging

# Lambda shows only warnings by default. This covers every module of the
# package, and leaves out the SDK, whose debug output can hold statements.
logging.getLogger("ledger").setLevel(logging.DEBUG)


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    **fields: object,
) -> None:
    logger.log(level, json.dumps({"event": event, **fields}))
