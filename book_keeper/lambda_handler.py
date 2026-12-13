"""Track and persist statement notifications delivered through SNS and SQS."""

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
from book_keeper.database_writer.aurora_client import AuroraClient, is_database_resuming
from book_keeper.ingestion_models import MessageReceipt

try:
    AURORA_CLIENT = AuroraClient() if os.environ.get("AURORA_CONNECTION") else None
    if AURORA_CLIENT is not None:
        AURORA_CLIENT.verify_connection()
except ClientError as error:
    if not is_database_resuming(error):
        raise RuntimeError(f"Aurora startup failed: {failure_code(error)}") from None
    # The first write retries the Data API while Aurora resumes from auto-pause.
except Exception as error:
    raise RuntimeError(f"Aurora startup failed: {failure_code(error)}") from None

BOOK_KEEPER = (
    BookKeeper(database_writer=AuroraWriter(AURORA_CLIENT))
    if AURORA_CLIENT is not None
    else None
)


class StatementIngestionError(RuntimeError):
    """An invocation failed before all messages could be acknowledged."""


def handler(event: dict, context: object) -> dict[str, int | bool]:
    """Return success only after the database has confirmed all message outcomes."""
    if AURORA_CLIENT is None or BOOK_KEEPER is None:
        raise StatementIngestionError("AURORA_CONNECTION is required for BookKeeper")
    if not isinstance(event, dict):
        raise StatementIngestionError("Expected a Lambda event object")
    if "Records" not in event:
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

    messages = event["Records"]
    if not isinstance(messages, list) or not messages:
        raise StatementIngestionError("Expected a nonempty SQS batch")
    processed = 0
    for message in messages:
        receipt = _message_receipt(message)
        try:
            processed += BOOK_KEEPER.process_message(receipt, message.get("body"))
        except Exception as error:
            raise StatementIngestionError(
                f"Statement ingestion failed [reason={failure_code(error)}]"
            ) from None
    # Lambda deletes the SQS messages after this successful return.
    return {"processed_statements": processed}


def _message_receipt(message: object) -> MessageReceipt:
    if not isinstance(message, dict) or message.get("eventSource") != "aws:sqs":
        raise StatementIngestionError("Expected an SQS message")
    queue_arn = message.get("eventSourceARN")
    message_id = message.get("messageId")
    if not all(
        isinstance(value, str) and value.strip() for value in (queue_arn, message_id)
    ):
        raise StatementIngestionError("Missing SQS queue ARN or message ID")
    try:
        attributes = message.get("attributes", {})
        receive_count = int(attributes.get("ApproximateReceiveCount", 1))
    except (AttributeError, TypeError, ValueError):
        raise StatementIngestionError("The SQS receive count is invalid") from None
    if receive_count < 1:
        raise StatementIngestionError("The SQS receive count is invalid")
    return MessageReceipt(queue_arn, message_id, receive_count)
