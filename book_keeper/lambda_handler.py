"""Track and persist statement notifications delivered through SNS and SQS."""

import json
import logging
import os
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from botocore.exceptions import ClientError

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
from book_keeper.database_writer import AuroraWriter
from book_keeper.database_writer.aurora_client import (
    AuroraClient,
    is_database_resuming,
)
from book_keeper.notifications import message_receipt
from book_keeper.statement_readers.api import build_default_service

try:
    AURORA_CLIENT = (
        AuroraClient() if os.environ.get("AURORA_CONNECTION") else None
    )
    if AURORA_CLIENT is not None:
        AURORA_CLIENT.verify_connection()
except ClientError as error:
    if not is_database_resuming(error):
        raise RuntimeError(
            f"Aurora startup failed: {failure_code(error)}"
        ) from None
    # The first write retries the Data API while Aurora resumes from auto-pause.
except Exception as error:
    raise RuntimeError(
        f"Aurora startup failed: {failure_code(error)}"
    ) from None

BOOK_KEEPER = (
    BookKeeper(
        database_writer=AuroraWriter(AURORA_CLIENT),
        statement_reader=build_default_service(),
    )
    if AURORA_CLIENT is not None
    else None
)


logger = logging.getLogger(__name__)


class StatementIngestionError(RuntimeError):
    """An invocation failed before all messages could be acknowledged."""


def handler(event: dict, context: object) -> dict[str, int | bool]:
    """Return success only after the database has confirmed all message outcomes."""
    if AURORA_CLIENT is None or BOOK_KEEPER is None:
        raise StatementIngestionError(
            "AURORA_CONNECTION is required for BookKeeper"
        )
    if not isinstance(event, dict):
        raise StatementIngestionError("Expected a Lambda event object")
    if event == {} or event == {"action": "test_aurora_connection"}:
        try:
            response = AURORA_CLIENT.execute_statement("SELECT 1")
        except Exception as error:
            raise StatementIngestionError(
                f"Aurora connection test failed: {failure_code(error)}"
            ) from None
        if response.get("records") != [[{"longValue": 1}]]:
            raise StatementIngestionError(
                "Aurora connection test returned an unexpected result"
            )
        return {"aurora_connected": True}

    messages = event.get("Records")
    if not isinstance(messages, list) or not messages:
        raise StatementIngestionError("Expected a nonempty SQS batch")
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
