"""Persist SQS receipts, statement claims, and source rows in Aurora."""

import json
from contextlib import nullcontext
from typing import Any
from uuid import uuid4

from book_keeper.database_writer.aurora_client import AuroraClient
from book_keeper.database_writer.serialization import (
    order_batches,
    record_batches,
    result_fingerprint,
    source_batches,
    statement_fields,
)
from book_keeper.ingestion_models import (
    MessageReceipt,
    StatementClaim,
    StatementRevision,
)
from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)


class StatementPersistenceError(RuntimeError):
    """A database operation did not confirm ownership or persistence."""


class StatementBusyError(StatementPersistenceError):
    """Another invocation holds the claim for this statement revision."""


class StatementRevisionConflict(ValueError):
    """Changed statement content needs review before replacing an original."""


class PassbookNotLinkedError(ValueError):
    """Typed EPF rows must first say which passbook row they are."""


class AuroraWriter:
    """Write source data through an injected Data API client."""

    def __init__(self, client: AuroraClient) -> None:
        self.client = client

    def receive_message(
        self, receipt: MessageReceipt, body: object
    ) -> str | None:
        """Record delivery and return its token, or None for completed work."""
        token = str(uuid4())
        response = self.client.execute_statement(
            """
            INSERT INTO source.bookkeeper_messages AS message (
                sqs_message_id, receive_count, raw_sqs,
                processing_status, processing_token
            )
            VALUES (
                :message_id, :receive_count, CAST(:body AS jsonb), 'IN_PROGRESS',
                CAST(:token AS uuid)
            )
            ON CONFLICT (sqs_message_id) DO UPDATE SET
                raw_sqs = COALESCE(message.raw_sqs, EXCLUDED.raw_sqs),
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
                body=_notification_json(body),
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
        revisions: list[StatementRevision] | None = None,
    ) -> None:
        """Only the current receipt owner can validate or finish the message."""
        response = self.client.execute_statement(
            """
            UPDATE source.bookkeeper_messages
            SET processing_status = :status,
                statement_revisions = COALESCE(
                    CAST(:revisions AS jsonb), statement_revisions
                ),
                validation_status = COALESCE(:validation_status, validation_status),
                processing_token = CASE WHEN :status = 'IN_PROGRESS'
                    THEN processing_token ELSE NULL END,
                completed_at = CASE WHEN :status = 'COMPLETED'
                    THEN CURRENT_TIMESTAMP ELSE NULL END,
                error_code = :error_code
            WHERE sqs_message_id = :message_id
              AND processing_token = CAST(:token AS uuid)
              AND processing_status = 'IN_PROGRESS'
            """,
            parameters=_parameters(
                revisions=(
                    json.dumps(
                        [
                            {
                                "s3_bucket": r.bucket,
                                "s3_key": r.key,
                                "s3_version_id": r.version_id,
                            }
                            for r in revisions
                        ]
                    )
                    if revisions is not None
                    else None
                ),
                message_id=receipt.message_id,
                token=token,
                status=status,
                validation_status=validation_status,
                error_code=error_code,
            ),
        )
        if response.get("numberOfRecordsUpdated") != 1:
            raise StatementPersistenceError("The SQS message claim was lost")

    def claim_statement(
        self,
        revision: StatementRevision,
        document_type: str = "STATEMENT",
    ) -> StatementClaim | None:
        """Claim a revision atomically, or return None when it already completed."""
        token = str(uuid4())
        identity = _parameters(
            bucket=revision.bucket,
            key=revision.key,
            version_id=revision.version_id,
            document_type=document_type,
        )
        response = self.client.execute_statement(
            """
            INSERT INTO source.bookkeeper_tracker AS statement (
                s3_bucket, s3_key, s3_version_id, document_type, status,
                attempt_count, claim_token, lease_expires_at
            )
            VALUES (
                :bucket, :key, :version_id, :document_type, 'IN_PROGRESS', 1,
                CAST(:token AS uuid), CURRENT_TIMESTAMP + INTERVAL '125 seconds'
            )
            ON CONFLICT (s3_bucket, s3_key, s3_version_id) DO UPDATE SET
                status = 'IN_PROGRESS',
                attempt_count = statement.attempt_count + 1,
                claim_token = EXCLUDED.claim_token,
                lease_expires_at = EXCLUDED.lease_expires_at,
                updated_at = CURRENT_TIMESTAMP,
                error_code = NULL
            WHERE statement.document_type = EXCLUDED.document_type
              AND statement.status NOT IN ('COMPLETED', 'DUPLICATE')
              AND (statement.status <> 'IN_PROGRESS'
                   OR statement.lease_expires_at <= clock_timestamp())
            RETURNING CAST(statement_uuid AS text)
            """,
            parameters=identity + _parameters(token=token),
        )
        if response.get("records"):
            return StatementClaim(
                response["records"][0][0]["stringValue"], token
            )

        existing = self.client.execute_statement(
            """
            SELECT 1 FROM source.bookkeeper_tracker
            WHERE s3_bucket = :bucket AND s3_key = :key AND s3_version_id = :version_id
              AND document_type = :document_type
              AND status IN ('COMPLETED', 'DUPLICATE')
            """,
            parameters=identity,
        )
        if existing.get("records"):
            return None
        raise StatementBusyError(
            "The statement revision is already being processed"
        )

    def save_statement(
        self,
        claim: StatementClaim,
        result: StatementResult,
        *,
        transaction_id: str | None = None,
    ) -> bool:
        """Save one statement, optionally inside a verified recovery transaction."""
        batches = source_batches(result.transactions)
        fields = statement_fields(result)
        fingerprint = result_fingerprint(result)
        orders = list(order_batches(result))
        collections = (
            ("trade_source_tracker", result.trades),
            ("charge_source_tracker", result.charges),
            ("asset_source_tracker", result.assets),
            ("pension_source_tracker", result.pensions),
            ("salary_source_tracker", result.salaries),
            ("us_transactions", result.us_transactions),
        )
        investments = [
            (table, batch)
            for table, rows in collections
            for batch in record_batches(rows)
        ]
        passbook = list(record_batches(result.passbook_entries))
        # Only keyed documents need migration 0014.
        key_argument, key_parameter = "", []
        if result.document_key is not None:
            key_argument = ", :document_key"
            key_parameter = _parameters(document_key=result.document_key)
        owner = _parameters(
            statement_uuid=claim.statement_uuid, token=claim.token
        )
        scope = (
            self.client.transaction()
            if transaction_id is None
            else nullcontext(transaction_id)
        )
        with scope as transaction_id:
            decision = self.client.execute_statement(
                f"""
                SELECT source.prepare_statement(
                    CAST(:statement_uuid AS uuid), CAST(:token AS uuid),
                    :fingerprint, :pdf, CAST(:metadata AS jsonb){key_argument}
                )
                """,
                parameters=owner
                + _parameters(
                    fingerprint=fingerprint,
                    pdf=result.pdf_sha256,
                    metadata=fields["metadata"],
                )
                + key_parameter,
                transaction_id=transaction_id,
            )
            records = decision.get("records")
            outcome = records[0][0].get("stringValue") if records else None
            if outcome == "DUPLICATE":
                return False
            if outcome == "CONFLICT":
                raise StatementRevisionConflict(
                    "Statement needs revision review"
                )
            if outcome != "INSERT":
                raise StatementPersistenceError("The statement claim was lost")

            for batch in batches:
                inserted = self.client.execute_statement(
                    """
                    INSERT INTO source.source_tracker (
                        statement_uuid, source_row_locator, transaction_hash,
                        transaction_date, posted_date, description, direction,
                        amount, currency, reward_points, institution_code,
                        statement_type, account_reference, raw_fields,
                        reference_number, running_balance, value_date,
                        transaction_time, source_page_number
                    )
                    SELECT CAST(:statement_uuid AS uuid), source_row_locator,
                        transaction_hash, transaction_date, posted_date,
                        description, direction, amount, currency, reward_points,
                        institution_code, statement_type, account_reference, raw_fields,
                        reference_number, running_balance, value_date,
                        transaction_time, source_page_number
                    FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS row (
                        source_row_locator text, transaction_hash text,
                        transaction_date date, posted_date date, description text,
                        direction text, amount numeric, currency text,
                        reward_points bigint, institution_code text,
                        statement_type text, account_reference text, raw_fields jsonb,
                        reference_number text, running_balance numeric, value_date date,
                        transaction_time time, source_page_number integer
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

            for table, batch in investments:
                # Table names come from the fixed list above. Set the owner
                # from the claim, never from values in the document.
                inserted = self.client.execute_statement(
                    f"""
                    INSERT INTO source.{table}
                    SELECT (jsonb_populate_record(CAST(NULL AS source.{table}),
                        item || jsonb_build_object('statement_uuid', CAST(:statement_uuid AS uuid)))).*
                    FROM jsonb_array_elements(CAST(:rows AS jsonb)) AS records(item)
                    """,
                    parameters=_parameters(
                        statement_uuid=claim.statement_uuid,
                        rows="[" + ",".join(batch) + "]",
                    ),
                    transaction_id=transaction_id,
                )
                if inserted.get("numberOfRecordsUpdated") != len(batch):
                    raise StatementPersistenceError(
                        "Incomplete investment PDF insert"
                    )

            if passbook:
                self._add_passbook_rows(
                    claim, result, passbook, transaction_id
                )

            for batch in orders:
                inserted = self.client.execute_statement(
                    """
                    INSERT INTO source.investment_source_tracker (
                        statement_uuid,source_row_locator,report_type,received_at,
                        transaction_date,fund,folio,settlement_type,units,nav,
                        amount,stamp_duty,exit_load,stt,raw_cells
                    )
                    SELECT CAST(:statement_uuid AS uuid), r.*
                    FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(
                        source_row_locator text,report_type text,received_at timestamptz,
                        transaction_date date,fund text,folio text,settlement_type text,
                        units numeric,nav numeric,amount numeric,stamp_duty numeric,
                        exit_load numeric,stt numeric,raw_cells jsonb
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
                        "Incomplete investment insert"
                    )

            completed = self.client.execute_statement(
                """
                UPDATE source.bookkeeper_tracker
                SET institution_code = :institution_code,
                    statement_type = :statement_type,
                    statement_period_start = CAST(:period_start AS date),
                    statement_period_end = CAST(:period_end AS date),
                    statement_metadata = CAST(:metadata AS jsonb),
                    status = 'COMPLETED', completed_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP, error_code = NULL,
                    claim_token = NULL, lease_expires_at = NULL
                WHERE statement_uuid = CAST(:statement_uuid AS uuid)
                  AND claim_token = CAST(:token AS uuid) AND status = 'IN_PROGRESS'
                  AND lease_expires_at > clock_timestamp()
                """,
                parameters=owner + _parameters(**fields),
                transaction_id=transaction_id,
            )
            if completed.get("numberOfRecordsUpdated") != 1:
                raise StatementPersistenceError(
                    "The statement claim expired during saving"
                )
        return True

    def _add_passbook_rows(
        self,
        claim: StatementClaim,
        result: StatementResult,
        batches: list[list[str]],
        transaction_id: str,
    ) -> None:
        """Add only what is missing. The database compares the saved rows."""
        if len(batches) != 1:
            raise StatementValidationError("Passbook exceeds one request")
        response = self.client.execute_statement(
            """
            SELECT source.add_passbook_rows(
                CAST(:statement_uuid AS uuid), :member, CAST(:year AS integer),
                CAST(:printed_at AS timestamp), CAST(:rows AS jsonb)
            )
            """,
            parameters=_parameters(
                statement_uuid=claim.statement_uuid,
                member=result.metadata["account_group"],
                year=result.metadata["financial_year"],
                printed_at=result.metadata["printed_at"],
                rows="[" + ",".join(batches[0]) + "]",
            ),
            transaction_id=transaction_id,
        )
        records = response.get("records")
        outcome = records[0][0].get("stringValue") if records else None
        if outcome == "UNLINKED":
            raise PassbookNotLinkedError("Link the saved rows first")
        if outcome == "CONFLICT":
            raise StatementRevisionConflict("A saved passbook row changed")
        if outcome != "SAVED":
            raise StatementPersistenceError("Incomplete passbook insert")

    def fail_statement(
        self, claim: StatementClaim, status: str, error_code: str
    ) -> None:
        """Record failure once the source transaction has rolled back."""
        response = self.client.execute_statement(
            """
            UPDATE source.bookkeeper_tracker
            SET status = :status, error_code = :error_code,
                updated_at = CURRENT_TIMESTAMP, claim_token = NULL,
                lease_expires_at = NULL
            WHERE statement_uuid = CAST(:statement_uuid AS uuid)
              AND claim_token = CAST(:token AS uuid) AND status = 'IN_PROGRESS'
              AND lease_expires_at > clock_timestamp()
            """,
            parameters=_parameters(
                statement_uuid=claim.statement_uuid,
                token=claim.token,
                status=status,
                error_code=error_code,
            ),
        )
        if response.get("numberOfRecordsUpdated") != 1:
            raise StatementPersistenceError(
                "Could not confirm failure of the claimed statement"
            )


def _notification_json(body: object) -> str | None:
    """Capture the S3 body only. Malformed deliveries still need a receipt."""
    if not isinstance(body, str):
        return None
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict):
            encoded = json.dumps(parsed, allow_nan=False)
            # PostgreSQL JSONB cannot represent a decoded NUL.
            if "\\u0000" not in encoded:
                return encoded
    except (ValueError, RecursionError):
        pass
    return json.dumps(body)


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
