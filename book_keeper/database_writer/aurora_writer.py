"""Persist SQS receipts, statement claims, and source rows in Aurora."""

import json
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
from typing import Any
from uuid import uuid4

from book_keeper.database_writer.aurora_client import AuroraClient
from book_keeper.ingestion_models import (
    MessageReceipt,
    StatementClaim,
    StatementRevision,
)
from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)


class StatementPersistenceError(RuntimeError):
    """A database operation did not confirm ownership or persistence."""


class StatementBusyError(StatementPersistenceError):
    """Another invocation holds the claim for this statement revision."""


class AuroraWriter:
    """Write source data through an injected Data API client."""

    def __init__(self, client: AuroraClient) -> None:
        self.client = client

    def receive_message(self, receipt: MessageReceipt) -> str | None:
        """Record delivery and return its token, or None for completed work."""
        token = str(uuid4())
        response = self.client.execute_statement(
            """
            INSERT INTO source.bookkeeper_messages AS message (
                queue_arn, sqs_message_id, receive_count,
                processing_status, processing_token
            )
            VALUES (
                :queue_arn, :message_id, :receive_count, 'IN_PROGRESS',
                CAST(:token AS uuid)
            )
            ON CONFLICT (queue_arn, sqs_message_id) DO UPDATE SET
                last_received_at = CURRENT_TIMESTAMP,
                receive_count = GREATEST(message.receive_count, EXCLUDED.receive_count),
                processing_status = CASE WHEN message.processing_status = 'COMPLETED'
                    THEN 'COMPLETED' ELSE 'IN_PROGRESS' END,
                processing_token = CASE WHEN message.processing_status = 'COMPLETED'
                    THEN NULL ELSE EXCLUDED.processing_token END,
                error_code = NULL
            RETURNING processing_status
            """,
            parameters=_parameters(
                queue_arn=receipt.queue_arn,
                message_id=receipt.message_id,
                receive_count=receipt.receive_count,
                token=token,
            ),
        )
        if response["records"][0][0]["stringValue"] == "COMPLETED":
            return None
        return token

    def update_message(
        self,
        receipt: MessageReceipt,
        token: str,
        status: str,
        *,
        validation_status: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """Only the current receipt owner can validate or finish the message."""
        response = self.client.execute_statement(
            """
            UPDATE source.bookkeeper_messages
            SET processing_status = :status,
                validation_status = COALESCE(:validation_status, validation_status),
                processing_token = CASE WHEN :status = 'IN_PROGRESS'
                    THEN processing_token ELSE NULL END,
                completed_at = CASE WHEN :status = 'COMPLETED'
                    THEN CURRENT_TIMESTAMP ELSE NULL END,
                error_code = :error_code
            WHERE queue_arn = :queue_arn AND sqs_message_id = :message_id
              AND processing_token = CAST(:token AS uuid)
              AND processing_status = 'IN_PROGRESS'
            """,
            parameters=_parameters(
                queue_arn=receipt.queue_arn,
                message_id=receipt.message_id,
                token=token,
                status=status,
                validation_status=validation_status,
                error_code=error_code,
            ),
        )
        if response.get("numberOfRecordsUpdated") != 1:
            raise StatementPersistenceError("The SQS message claim was lost")

    def claim_statement(self, revision: StatementRevision) -> StatementClaim | None:
        """Claim a revision atomically, or return None when it already completed."""
        token = str(uuid4())
        identity = _parameters(
            bucket=revision.bucket, key=revision.key, version_id=revision.version_id
        )
        response = self.client.execute_statement(
            """
            INSERT INTO source.bookkeeper_tracker AS statement (
                s3_bucket, s3_key, s3_version_id, status,
                attempt_count, claim_token, lease_expires_at
            )
            VALUES (
                :bucket, :key, :version_id, 'IN_PROGRESS', 1,
                CAST(:token AS uuid), CURRENT_TIMESTAMP + INTERVAL '3 minutes'
            )
            ON CONFLICT (s3_bucket, s3_key, s3_version_id) DO UPDATE SET
                status = 'IN_PROGRESS',
                attempt_count = statement.attempt_count + 1,
                claim_token = EXCLUDED.claim_token,
                lease_expires_at = EXCLUDED.lease_expires_at,
                updated_at = CURRENT_TIMESTAMP,
                error_code = NULL
            WHERE statement.status <> 'COMPLETED'
              AND (statement.status <> 'IN_PROGRESS'
                   OR statement.lease_expires_at <= clock_timestamp())
            RETURNING CAST(statement_uuid AS text)
            """,
            parameters=identity + _parameters(token=token),
        )
        if response.get("records"):
            return StatementClaim(response["records"][0][0]["stringValue"], token)

        existing = self.client.execute_statement(
            """
            SELECT 1 FROM source.bookkeeper_tracker
            WHERE s3_bucket = :bucket AND s3_key = :key AND s3_version_id = :version_id
              AND status = 'COMPLETED'
            """,
            parameters=identity,
        )
        if existing.get("records"):
            return None
        raise StatementBusyError("The statement revision is already being processed")

    def insert_transactions(
        self, claim: StatementClaim, transactions: list[FinancialTransaction]
    ) -> None:
        """Write the source rows and complete the statement in one transaction."""
        batches = _source_batches(transactions)
        owner = _parameters(statement_uuid=claim.statement_uuid, token=claim.token)
        with self.client.transaction() as transaction_id:
            locked = self.client.execute_statement(
                """
                SELECT 1 FROM source.bookkeeper_tracker
                WHERE statement_uuid = CAST(:statement_uuid AS uuid)
                  AND claim_token = CAST(:token AS uuid) AND status = 'IN_PROGRESS'
                  AND lease_expires_at > clock_timestamp()
                FOR UPDATE
                """,
                parameters=owner,
                transaction_id=transaction_id,
            )
            if not locked.get("records"):
                raise StatementPersistenceError("The statement claim was lost")

            for batch in batches:
                inserted = self.client.execute_statement(
                    """
                    INSERT INTO source.source_tracker (
                        statement_uuid, source_row_locator, transaction_hash,
                        transaction_date, posted_date, description, direction,
                        amount, currency, reward_points, institution_code,
                        statement_type, account_reference, raw_fields
                    )
                    SELECT CAST(:statement_uuid AS uuid), source_row_locator,
                        transaction_hash, transaction_date, posted_date,
                        description, direction, amount, currency, reward_points,
                        institution_code, statement_type, account_reference, raw_fields
                    FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS row (
                        source_row_locator text, transaction_hash text,
                        transaction_date date, posted_date date, description text,
                        direction text, amount numeric, currency text,
                        reward_points bigint, institution_code text,
                        statement_type text, account_reference text, raw_fields jsonb
                    )
                    """,
                    parameters=_parameters(
                        statement_uuid=claim.statement_uuid,
                        rows="[" + ",".join(batch) + "]",
                    ),
                    transaction_id=transaction_id,
                )
                if inserted.get("numberOfRecordsUpdated") != len(batch):
                    raise StatementPersistenceError(
                        "Aurora did not insert every source row"
                    )

            completed = self.client.execute_statement(
                """
                UPDATE source.bookkeeper_tracker
                SET status = 'COMPLETED', completed_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP, error_code = NULL,
                    claim_token = NULL, lease_expires_at = NULL
                WHERE statement_uuid = CAST(:statement_uuid AS uuid)
                  AND claim_token = CAST(:token AS uuid) AND status = 'IN_PROGRESS'
                  AND lease_expires_at > clock_timestamp()
                """,
                parameters=owner,
                transaction_id=transaction_id,
            )
            if completed.get("numberOfRecordsUpdated") != 1:
                raise StatementPersistenceError(
                    "The statement claim expired during saving"
                )

    def fail_statement(
        self, claim: StatementClaim, status: str, error_code: str
    ) -> None:
        """Record failure once the source transaction has rolled back."""
        self.client.execute_statement(
            """
            UPDATE source.bookkeeper_tracker
            SET status = :status, error_code = :error_code,
                updated_at = CURRENT_TIMESTAMP, claim_token = NULL,
                lease_expires_at = NULL
            WHERE statement_uuid = CAST(:statement_uuid AS uuid)
              AND claim_token = CAST(:token AS uuid) AND status = 'IN_PROGRESS'
            """,
            parameters=_parameters(
                statement_uuid=claim.statement_uuid,
                token=claim.token,
                status=status,
                error_code=error_code,
            ),
        )


def _parameters(**values: str | int | None) -> list[dict[str, Any]]:
    parameters = []
    for name, value in values.items():
        if value is None:
            field = {"isNull": True}
        elif isinstance(value, int):
            field = {"longValue": value}
        else:
            field = {"stringValue": value}
        parameters.append({"name": name, "value": field})
    return parameters


def _source_batches(transactions: list[FinancialTransaction]) -> list[list[str]]:
    """Bound request sizes while preparing data before the transaction opens."""
    batches = []
    batch: list[str] = []
    size = 0
    for index, row in enumerate(transactions, start=1):
        encoded = _encode_source_row(index, row)
        row_size = len(encoded.encode("utf-8")) + 1
        if batch and (len(batch) == 100 or size + row_size > 256 * 1024):
            batches.append(batch)
            batch = []
            size = 0
        batch.append(encoded)
        size += row_size
    if batch:
        batches.append(batch)
    return batches


def _encode_source_row(index: int, row: FinancialTransaction) -> str:
    amount = format(row.amount, "f")
    canonical_amount = amount.rstrip("0").rstrip(".") if "." in amount else amount
    fingerprint = json.dumps(
        [
            row.institution_key,
            row.account_identifier,
            row.transaction_date.isoformat(),
            row.currency,
            row.direction,
            canonical_amount,
            " ".join(row.description.casefold().split()),
            row.reference_number,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return json.dumps(
        {
            "source_row_locator": str(index),
            "transaction_hash": sha256(fingerprint.encode("utf-8")).hexdigest(),
            "transaction_date": row.transaction_date,
            "posted_date": row.posted_date,
            "description": row.description,
            "direction": row.direction,
            "amount": row.amount,
            "currency": row.currency,
            "reward_points": row.reward_points,
            "institution_code": row.institution_key,
            "statement_type": row.source_type,
            "account_reference": row.account_identifier,
            "raw_fields": asdict(row),
        },
        default=_encode_exact_value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def _encode_exact_value(value: object) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("Unsupported value in the extracted transaction")
