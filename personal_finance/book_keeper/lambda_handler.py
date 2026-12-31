"""Track and persist statement notifications delivered through SNS and SQS."""

import json
import logging
import os
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

# Restore the package namespace when Lambda loads the flattened ZIP.
if not __package__ and "book_keeper" not in sys.modules:
    package_directory = Path(__file__).resolve().parent
    package_spec = spec_from_file_location(
        "book_keeper",
        package_directory / "__init__.py",
        submodule_search_locations=[str(package_directory)],
    )
    if package_spec is None or package_spec.loader is None:
        raise ImportError("Could not initialize the BookKeeper package")
    package_module = module_from_spec(package_spec)
    sys.modules["book_keeper"] = package_module
    try:
        package_spec.loader.exec_module(package_module)
    except Exception:
        del sys.modules["book_keeper"]
        raise

from book_keeper.book_keeper import BookKeeper, failure_code
from book_keeper.database_writer.aurora_client import (
    AuroraClient,
    AuroraStartupError,
)
from book_keeper.database_writer.aurora_writer import AuroraWriter
from book_keeper.database_writer.notification_writer import NotificationWriter
from book_keeper.investments.coin import CoinReader
from book_keeper.notification_readers import NotificationReader
from book_keeper.notifications import message_receipt
from book_keeper.statement_readers.api import build_default_service

logger = logging.getLogger(__name__)
# Lambda shows only warnings by default. Lower the level for BookKeeper alone:
# SDK and PDF debug output can hold credentials and statement text. The flattened
# ZIP loads this module outside the package, so set its logger too.
for _name in ("book_keeper", __name__):
    logging.getLogger(_name).setLevel(logging.DEBUG)

try:
    AURORA_CLIENT = (
        AuroraClient() if os.environ.get("AURORA_CONNECTION") else None
    )
    if AURORA_CLIENT is not None:
        AURORA_CLIENT.verify_connection()
except AuroraStartupError as error:
    raise RuntimeError(f"Aurora startup failed: {error}") from None
except Exception as error:
    raise RuntimeError(
        f"Aurora startup failed: {failure_code(error)}"
    ) from None

BOOK_KEEPER = (
    BookKeeper(
        database_writer=AuroraWriter(AURORA_CLIENT),
        statement_reader=build_default_service(),
        # Without these settings every notification path is rejected.
        notification_reader=NotificationReader(
            os.environ.get("INPUT_BUCKET", ""),
            os.environ.get("INPUT_OBJECT_PREFIX", ""),
        ),
        notification_writer=NotificationWriter(AURORA_CLIENT),
        coin_reader=(
            CoinReader(
                os.environ.get("INPUT_BUCKET", ""),
                os.environ.get("INPUT_OBJECT_PREFIX", "") + "investments/",
            )
            if os.environ.get("INPUT_OBJECT_PREFIX", "").endswith("/")
            else None
        ),
    )
    if AURORA_CLIENT is not None
    else None
)


_MAX_READINESS_SECONDS = 90
_PROCESSING_RESERVE_SECONDS = 30


class StatementIngestionError(RuntimeError):
    """An invocation failed before all messages could be acknowledged."""


def _wait_for_aurora(client: AuroraClient, context: object) -> None:
    """Leave time to process documents or return a failure to SQS."""
    budget = _MAX_READINESS_SECONDS
    remaining_ms = getattr(context, "get_remaining_time_in_millis", None)
    if callable(remaining_ms):
        budget = min(
            budget, remaining_ms() / 1000 - _PROCESSING_RESERVE_SECONDS
        )
    try:
        client.wait_until_ready(timeout_seconds=max(0, budget))
    except AuroraStartupError as error:
        raise StatementIngestionError(
            f"Aurora readiness failed: {error}"
        ) from None
    except Exception as error:
        raise StatementIngestionError(
            f"Aurora readiness failed: {failure_code(error)}"
        ) from None


def handler(event: dict, context: object) -> dict[str, int | bool]:
    """Return success only after the database has confirmed all message outcomes."""
    if AURORA_CLIENT is None or BOOK_KEEPER is None:
        raise StatementIngestionError(
            "AURORA_CONNECTION is required for BookKeeper"
        )
    if not isinstance(event, dict):
        raise StatementIngestionError("Expected a Lambda event object")
    manual_test = event == {} or event == {"action": "test_aurora_connection"}
    messages = event.get("Records")
    if not manual_test and (not isinstance(messages, list) or not messages):
        raise StatementIngestionError("Expected a nonempty SQS batch")

    # A warm Lambda can outlive the database's auto-pause interval.
    _wait_for_aurora(AURORA_CLIENT, context)
    if manual_test:
        return {"aurora_connected": True}

    processed = 0
    failures = []
    for message in messages:
        try:
            receipt = message_receipt(message)
            processed += BOOK_KEEPER.process_message(
                receipt, message.get("body")
            )
        except Exception as error:
            failures.append(failure_code(error))

    # The event source uses BatchSize 1 without partial batch responses.
    # Raise after all records so Lambda never acknowledges a failed delivery.
    log = logger.warning if failures else logger.info
    log(
        json.dumps(
            {
                "event": "ingestion_finished",
                "messages": len(messages),
                "processed_statements": processed if not failures else None,
                "failed_messages": len(failures),
                "reasons": failures,
            }
        )
    )
    if failures:
        raise StatementIngestionError(
            f"Statement ingestion failed [reason={failures[0]}]"
        )
    return {"processed_statements": processed}
