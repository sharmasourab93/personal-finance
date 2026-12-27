"""Save one email alert with the outcome of its S3 revision."""

import json
from dataclasses import asdict
from datetime import date, datetime, time
from decimal import Decimal

from botocore.exceptions import BotoCoreError, ClientError

from book_keeper.database_writer.aurora_client import (
    AuroraClient,
    _transient_reason,
)
from book_keeper.database_writer.aurora_writer import (
    StatementPersistenceError,
    _parameters,
)
from book_keeper.ingestion_models import StatementClaim
from book_keeper.notification_readers.models import TransactionNotification


class NotificationConflict(ValueError):
    """A saved alert has the same key but different content."""


class NotificationOutcomeUnknown(StatementPersistenceError):
    """The write may have succeeded, so its claim must be left to expire."""


# Alert columns with their SQL types, as migration 0010 defines them.
_COLUMNS = {
    "message_key": "text",
    "schema_version": "integer",
    "provider": "text",
    "message_id": "text",
    "thread_id": "text",
    "selected_label": "text",
    "received_at": "timestamptz",
    "processed_at": "timestamptz",
    "transaction_date": "date",
    "posted_date": "date",
    "description": "text",
    "direction": "text",
    "amount": "numeric",
    "currency": "text",
    "reward_points": "bigint",
    "source_comments": "text",
    "institution_code": "text",
    "statement_type": "text",
    "account_reference": "text",
    "reference_number": "text",
    "running_balance": "numeric",
    "value_date": "date",
    "transaction_time": "time",
    "source_page_number": "integer",
}
_NAMES = ", ".join(_COLUMNS)
_ALERT = "jsonb_to_record(CAST(:notification AS jsonb)) AS alert ({})".format(
    ", ".join(f"{name} {kind}" for name, kind in _COLUMNS.items())
)
# Processing the same email again changes only its processing time.
_SAME = " AND ".join(
    f"saved.{name} IS NOT DISTINCT FROM alert.{name}"
    for name in _COLUMNS
    if name != "processed_at"
)

_LOCK = """
SELECT 1 FROM source.bookkeeper_tracker
WHERE statement_uuid = CAST(:document_id AS uuid)
  AND document_type = 'NOTIFICATION'
  AND claim_token = CAST(:token AS uuid) AND status = 'IN_PROGRESS'
  AND lease_expires_at > clock_timestamp()
FOR UPDATE
"""
_INSERT = f"""
INSERT INTO source.transaction_notifications (document_id, {_NAMES})
SELECT CAST(:document_id AS uuid), {_NAMES}
FROM {_ALERT}
ON CONFLICT (message_key) DO NOTHING
RETURNING CAST(notification_id AS text)
"""
_COMPARE = f"""
SELECT CAST(saved.document_id AS text), {_SAME}
FROM source.transaction_notifications AS saved
JOIN {_ALERT} ON saved.message_key = alert.message_key
"""
_FINISH = """
UPDATE source.bookkeeper_tracker
SET status = :status, duplicate_of = CAST(:duplicate_of AS uuid),
    completed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP,
    error_code = NULL, claim_token = NULL, lease_expires_at = NULL
WHERE statement_uuid = CAST(:document_id AS uuid)
  AND document_type = 'NOTIFICATION'
  AND claim_token = CAST(:token AS uuid) AND status = 'IN_PROGRESS'
  AND lease_expires_at > clock_timestamp()
"""


class NotificationWriter:
    """Write alerts apart from confirmed statement postings."""

    def __init__(self, client: AuroraClient) -> None:
        self.client = client

    def save_notification(
        self, claim: StatementClaim, notification: TransactionNotification
    ) -> bool:
        """Return True for a new alert and False for an exact copy."""
        try:
            return self._save(claim, _encode(notification))
        except (ClientError, BotoCoreError) as error:
            if _transient_reason(error) is None:
                raise
            raise NotificationOutcomeUnknown(
                "Aurora did not confirm the alert"
            ) from error

    def _save(self, claim: StatementClaim, notification: str) -> bool:
        owner = _parameters(
            document_id=claim.statement_uuid, token=claim.token
        )
        alert = _parameters(notification=notification)
        with self.client.transaction() as transaction_id:

            def execute(sql, parameters):
                return self.client.execute_statement(
                    sql, parameters=parameters, transaction_id=transaction_id
                )

            if not execute(_LOCK, owner).get("records"):
                raise StatementPersistenceError(
                    "The notification claim was lost"
                )
            inserted = execute(
                _INSERT,
                _parameters(document_id=claim.statement_uuid) + alert,
            ).get("records")
            original = None
            if not inserted:
                records = execute(_COMPARE, alert).get("records")
                if not records:
                    raise StatementPersistenceError(
                        "Aurora neither saved nor found the alert"
                    )
                document_id, same = records[0]
                if same.get("booleanValue") is not True:
                    raise NotificationConflict("The saved alert differs")
                original = document_id["stringValue"]

            finished = execute(
                _FINISH,
                owner
                + _parameters(
                    status="COMPLETED" if inserted else "DUPLICATE",
                    duplicate_of=original,
                ),
            )
            if finished.get("numberOfRecordsUpdated") != 1:
                raise StatementPersistenceError(
                    "The notification claim expired during saving"
                )
        return bool(inserted)


def _encode(notification: TransactionNotification) -> str:
    """Send money as exact text and dates in ISO format."""

    def exact(value):
        if isinstance(value, Decimal):
            return format(value, "f")
        if isinstance(value, (date, datetime, time)):
            return value.isoformat()
        raise TypeError("Unsupported value in the notification")

    return json.dumps(asdict(notification), default=exact, allow_nan=False)
