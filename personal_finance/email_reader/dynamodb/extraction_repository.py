"""Map extraction state to the email transactions table."""

from collections.abc import Mapping

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import (
    EmailIdentity,
    ExtractionRegistration,
    ExtractionResult,
    MailExport,
)
from email_reader.dynamodb.email_reader_dynamodb_api import (
    EmailReaderDynamoDBApi,
)


class DynamoDBExtractionRepository:
    """Persist extraction state through the shared DynamoDB adapter."""

    def __init__(
        self,
        dynamodb: EmailReaderDynamoDBApi,
        table_name: str,
        default_provider: str,
    ) -> None:
        """Bind the table and a provider fallback for older rows."""
        if not table_name:
            raise EmailReaderError("invalid_extraction_configuration")
        self._dynamodb = dynamodb
        self._table = table_name
        self._default_provider = default_provider

    def load(self, identity: EmailIdentity) -> ExtractionRegistration | None:
        """Read the routing fields and status for a registered email."""
        row = self._dynamodb.get_email(self._table, **identity)
        if row is None:
            return None

        # Older registration rows inherit the connection's provider.
        provider = row.get("provider", self._default_provider)
        label = row.get("selected_label")
        status = row.get("extraction_status")
        if status is not None and not isinstance(status, str):
            raise EmailReaderError("invalid_extraction_status")

        processing_type = row.get("processing_type")
        if processing_type not in (None, "PDF", "NOTIFICATION"):
            raise EmailReaderError("invalid_processing_type")

        details = {
            name: value if isinstance(value := row.get(name), str) else None
            for name in (
                "thread_id",
                "received_at_utc",
                "received_at_local",
                "sender",
                "subject",
            )
        }

        return ExtractionRegistration(
            provider=provider if isinstance(provider, str) else None,
            password_alias=label if isinstance(label, str) and label else None,
            status=status,
            mail_export=self._mail_export(row.get("mail_export")),
            processing_type=processing_type,
            **details,
        )

    @staticmethod
    def _mail_export(value: object) -> MailExport | None:
        """Read the stored export plan without trusting incomplete records."""
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise EmailReaderError("invalid_mail_export")
        destination = value.get("destination")
        timestamp = value.get("processed_at")
        if not isinstance(destination, Mapping):
            raise EmailReaderError("invalid_mail_export")
        bucket, key = destination.get("bucket"), destination.get("key")
        if not all(
            isinstance(part, str) and part for part in (timestamp, bucket, key)
        ):
            raise EmailReaderError("invalid_mail_export")
        return {
            "processed_at": timestamp,
            "destination": {"bucket": bucket, "key": key},
        }

    def reserve_mail_export(
        self,
        identity: EmailIdentity,
        export: MailExport,
        *,
        expected_status: str | None,
    ) -> None:
        """Reserve the first JSON destination without overwriting another."""
        self._dynamodb.update_fields(
            self._table,
            identity,
            {"mail_export": export},
            conditions={
                "extraction_status": expected_status,
                "mail_export": None,
            },
        )

    def save(
        self,
        identity: EmailIdentity,
        result: ExtractionResult,
        *,
        expected_status: str | None,
    ) -> None:
        """Save the extraction outcome if the observed status still matches."""
        fields: dict[str, object] = {
            "extraction_status": result.status,
            "extraction_objects": list(result.documents),
            "extraction_error": result.error_code,
        }

        if result.attachment_outcomes:
            fields["attachment_outcomes"] = list(result.attachment_outcomes)
        if (
            result.exclusion_reason is not None
            or expected_status == "REPLAY_PENDING"
        ):
            fields["exclusion_reason"] = result.exclusion_reason

        if result.has_attachment is not None:
            fields["has_attachment"] = result.has_attachment

        self._dynamodb.update_fields(
            self._table,
            identity,
            fields,
            conditions={"extraction_status": expected_status},
        )
