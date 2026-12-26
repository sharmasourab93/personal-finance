"""Unit tests for extraction outcomes, replay, and attachment export."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from email_reader.core.contracts import (
    DocumentStorage,
    EmailReader,
    ExtractionRepository,
    PdfProcessor,
    ReaderResolver,
    StatementSettingsProvider,
)
from email_reader.core.errors import (
    DynamoDBError,
    EmailReaderError,
    GmailReaderError,
    PdfProcessingError,
    StorageError,
)
from email_reader.core.models import (
    EmailAttachment,
    EmailContent,
    EmailMessage,
    ExtractionRegistration,
    ExtractionResult,
    StatementSettings,
)
from email_reader.email_extraction import (
    EmailExtraction,
    MailTextExporter,
    PdfAttachmentExporter,
)
from email_reader.file_processor import MailTextProcessor

_CONNECTION = {
    "connection_id": "private-account",
    "user_id": "private-user",
    "provider": "gmail",
}
_IDENTITY = {
    "connection_id": "private-account",
    "message_id": "private-message",
}
_LABEL = "private-label"
_PDF = EmailAttachment(
    "private-attachment", "private-name.PDF", "application/octet-stream"
)
_NON_PDF = EmailAttachment("image-id", "photo.png", "image/png")
_SETTINGS = StatementSettings(
    password="private-password", s3_prefix="private-prefix"
)


@pytest.fixture
def ports():
    ports = SimpleNamespace(
        repository=Mock(spec_set=ExtractionRepository),
        readers=Mock(spec_set=ReaderResolver),
        settings=Mock(spec_set=StatementSettingsProvider),
        reader=Mock(spec_set=EmailReader),
        pdf=Mock(spec_set=PdfProcessor),
        storage=Mock(spec_set=DocumentStorage),
    )
    ports.repository.load.return_value = ExtractionRegistration(
        "gmail", _LABEL, None
    )
    ports.readers.resolve.return_value = ports.reader
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], (_PDF,)
    )
    ports.reader.read_attachment.return_value = b"private-encrypted-data"
    ports.settings.get_settings.return_value = _SETTINGS
    ports.pdf.unlock_pdf.return_value = b"private-clear-data"
    return ports


@pytest.fixture
def extraction(ports):
    return EmailExtraction(
        repository=ports.repository,
        readers=ports.readers,
        statement_settings=ports.settings,
        exporter=PdfAttachmentExporter(
            pdf=ports.pdf, storage=ports.storage, bucket="private-bucket"
        ),
        mail_exporter=MailTextExporter(
            processor=MailTextProcessor(),
            storage=ports.storage,
            bucket="private-bucket",
        ),
        connection=_CONNECTION,
    )


def test_rejects_mismatched_connection_before_loading_registration(
    extraction, ports
):
    with pytest.raises(EmailReaderError) as raised:
        extraction.run("wrong-account", _IDENTITY["message_id"])

    assert raised.value.code == "invalid_extraction_connection"
    assert ports.repository.mock_calls == ports.readers.mock_calls == []


@pytest.mark.parametrize(
    ("registration", "reason"),
    [
        (None, "registration_missing"),
        (ExtractionRegistration("gmail", _LABEL, "COMPLETED"), "COMPLETED"),
        (ExtractionRegistration("gmail", _LABEL, "NO_PDF"), "NO_PDF"),
        (ExtractionRegistration("gmail", _LABEL, "EXCLUDED"), "EXCLUDED"),
    ],
)
def test_missing_or_final_registration_does_no_provider_io(
    extraction, ports, caplog, registration, reason
):
    ports.repository.load.return_value = registration

    with caplog.at_level("INFO", logger="email_reader.email_extraction"):
        extraction.run(**_IDENTITY)

    assert ports.repository.mock_calls == [call.load(_IDENTITY)]
    assert ports.readers.mock_calls == ports.settings.mock_calls == []
    assert caplog.records[-1].event == "extraction_skipped"
    assert caplog.records[-1].reason == reason


def test_non_pdf_attachment_keeps_no_pdf_and_skips_secret_lookup(
    extraction, ports
):
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], (_NON_PDF,)
    )

    extraction.run(**_IDENTITY)

    ports.repository.save.assert_called_once_with(
        _IDENTITY,
        ExtractionResult((), has_attachment=True),
        expected_status=None,
    )
    assert ports.repository.save.call_args.args[1].status == "NO_PDF"
    assert (
        ports.settings.mock_calls
        == ports.pdf.mock_calls
        == ports.storage.mock_calls
        == []
    )
    ports.reader.read_attachment.assert_not_called()


def test_missing_body_has_a_sanitized_failure_and_uploads_nothing(
    extraction, ports
):
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], ()
    )

    extraction.run(**_IDENTITY)

    ports.storage.put_metadata.assert_not_called()
    ports.repository.save.assert_called_once_with(
        _IDENTITY,
        ExtractionResult(
            (), error_code="message_body_unavailable", has_attachment=False
        ),
        expected_status=None,
    )


def test_replays_failed_registration_and_uses_one_settings_lookup(
    extraction, ports
):
    second_pdf = EmailAttachment(
        "second-id", "private-name.PDF", "application/pdf"
    )
    third_pdf = EmailAttachment(
        "third-id", "", " Application/PDF; version=1.7 "
    )
    ports.repository.load.return_value = ExtractionRegistration(
        "other-provider", _LABEL, "FAILED"
    )
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], (_PDF, _NON_PDF, second_pdf, third_pdf)
    )
    ports.reader.read_attachment.side_effect = [b"first", b"second", b"third"]
    ports.pdf.unlock_pdf.side_effect = [
        b"first-unlocked",
        b"second-unlocked",
        b"third-unlocked",
    ]
    ports.storage.put_pdf.side_effect = [
        {"created": False},
        StorageError("s3_object_name_conflict"),
        {"created": False},
        {"created": False},
    ]

    extraction.run(**_IDENTITY)

    ports.readers.resolve.assert_called_once_with("other-provider")
    ports.reader.read_message.assert_called_once_with(*_IDENTITY.values())
    assert ports.reader.read_attachment.call_args_list == [
        call(*_IDENTITY.values(), attachment)
        for attachment in (_PDF, second_pdf, third_pdf)
    ]
    ports.settings.get_settings.assert_called_once_with(_CONNECTION, _LABEL)
    assert ports.pdf.unlock_pdf.call_args_list == [
        call(content, _SETTINGS.password)
        for content in (b"first", b"second", b"third")
    ]
    uploads = ports.storage.put_pdf.call_args_list
    assert [upload.args[0] for upload in uploads] == [
        b"first-unlocked",
        b"second-unlocked",
        b"second-unlocked",
        b"third-unlocked",
    ]
    assert uploads[0].args[1] == uploads[1].args[1]
    first_id, second_id, fallback_id, third_id = [
        upload.kwargs["source_id"] for upload in uploads
    ]
    assert len({first_id, second_id, third_id}) == 3
    assert second_id == fallback_id
    destinations = tuple(uploads[index].args[1] for index in (0, 2, 3))
    assert [destination["key"] for destination in destinations] == [
        "private-prefix/private-name.pdf",
        f"private-prefix/private-name-{second_id[:24]}.pdf",
        "private-prefix/document.pdf",
    ]
    ports.repository.save.assert_called_once_with(
        _IDENTITY,
        ExtractionResult(destinations, has_attachment=True),
        expected_status="FAILED",
    )
    assert ports.repository.save.call_args.args[1].status == "COMPLETED"


@pytest.mark.parametrize(
    ("port", "method", "error", "stage"),
    [
        (
            "readers",
            "resolve",
            EmailReaderError("unsupported_email_provider"),
            "resolve_reader",
        ),
        (
            "reader",
            "read_message",
            GmailReaderError("message_not_found"),
            "read_message",
        ),
        (
            "settings",
            "get_settings",
            EmailReaderError("invalid_statement_configuration"),
            "load_statement_settings",
        ),
        (
            "reader",
            "read_attachment",
            GmailReaderError("attachment_not_found"),
            "read_attachment",
        ),
        (
            "pdf",
            "unlock_pdf",
            PdfProcessingError("pdf_password_invalid"),
            "unlock_pdf",
        ),
        (
            "pdf",
            "unlock_pdf",
            PdfProcessingError("pdf_password_unavailable"),
            "unlock_pdf",
        ),
        ("pdf", "unlock_pdf", PdfProcessingError("invalid_pdf"), "unlock_pdf"),
        ("pdf", "unlock_pdf", PdfProcessingError("empty_pdf"), "unlock_pdf"),
        (
            "pdf",
            "unlock_pdf",
            PdfProcessingError("unreadable_pdf"),
            "unlock_pdf",
        ),
    ],
)
def test_terminal_error_is_saved_with_sanitized_stage_and_outcome(
    extraction, ports, caplog, port, method, error, stage
):
    getattr(getattr(ports, port), method).side_effect = error

    with caplog.at_level("DEBUG", logger="email_reader.email_extraction"):
        extraction.run(**_IDENTITY)

    ports.storage.put_pdf.assert_not_called()
    ports.repository.save.assert_called_once_with(
        _IDENTITY,
        ExtractionResult(
            (),
            error_code=error.code,
            has_attachment=(
                None if stage in {"resolve_reader", "read_message"} else True
            ),
        ),
        expected_status=None,
    )
    diagnostic = next(
        row for row in caplog.records if row.event == "stage_failed"
    )
    assert (diagnostic.stage, diagnostic.reason, diagnostic.levelname) == (
        stage,
        error.code,
        "WARNING",
    )
    outcome = caplog.records[-1]
    assert (outcome.event, outcome.outcome, outcome.stored_pdfs) == (
        "extraction_outcome_saved",
        "FAILED",
        0,
    )
    assert "private-" not in repr([vars(row) for row in caplog.records])


@pytest.mark.parametrize(
    ("registration", "settings", "stage", "reason"),
    [
        (
            ExtractionRegistration(None, _LABEL, None),
            _SETTINGS,
            "resolve_reader",
            "invalid_email_provider",
        ),
        (
            ExtractionRegistration("gmail", None, None),
            _SETTINGS,
            "load_statement_settings",
            "statement_route_not_configured",
        ),
        (
            ExtractionRegistration("gmail", _LABEL, None),
            StatementSettings(),
            "resolve_pdf_destination",
            "statement_route_not_configured",
        ),
        (
            ExtractionRegistration("gmail", _LABEL, None),
            StatementSettings(s3_prefix="reports/.."),
            "resolve_pdf_destination",
            "invalid_statement_s3_prefix",
        ),
    ],
)
def test_incomplete_configuration_fails_before_attachment_download(
    extraction, ports, caplog, registration, settings, stage, reason
):
    ports.repository.load.return_value = registration
    ports.settings.get_settings.return_value = settings

    extraction.run(**_IDENTITY)

    ports.reader.read_attachment.assert_not_called()
    assert ports.pdf.mock_calls == ports.storage.mock_calls == []
    ports.repository.save.assert_called_once_with(
        _IDENTITY,
        ExtractionResult(
            (),
            error_code=reason,
            has_attachment=None if stage == "resolve_reader" else True,
        ),
        expected_status=None,
    )
    diagnostic = next(
        row for row in caplog.records if row.event == "stage_failed"
    )
    assert (diagnostic.stage, diagnostic.reason) == (stage, reason)


@pytest.mark.parametrize(
    ("port", "method", "error", "stage"),
    [
        (
            "repository",
            "load",
            DynamoDBError("dynamodb_throttled"),
            "load_registration",
        ),
        (
            "reader",
            "read_message",
            GmailReaderError("gmail_temporarily_unavailable"),
            "read_message",
        ),
        (
            "settings",
            "get_settings",
            EmailReaderError("ssm_parameter_unavailable"),
            "load_statement_settings",
        ),
        ("storage", "put_pdf", StorageError("s3_upload_failed"), "store_pdf"),
        (
            "pdf",
            "unlock_pdf",
            RuntimeError("private-processor-exception"),
            "unlock_pdf",
        ),
        (
            "repository",
            "save",
            DynamoDBError("dynamodb_condition_failed"),
            "save_extraction_outcome",
        ),
    ],
)
def test_retryable_and_unexpected_failures_are_propagated_for_redelivery(
    extraction, ports, caplog, port, method, error, stage
):
    getattr(getattr(ports, port), method).side_effect = error

    with pytest.raises(type(error)) as raised:
        extraction.run(**_IDENTITY)

    assert raised.value is error
    assert ports.repository.save.call_count == (1 if method == "save" else 0)
    assert not any(
        getattr(row, "event", None) == "extraction_outcome_saved"
        for row in caplog.records
    )
    diagnostic = caplog.records[-1]
    assert (diagnostic.stage, diagnostic.reason, diagnostic.levelname) == (
        stage,
        getattr(error, "code", type(error).__name__),
        "ERROR",
    )
    assert "private-" not in repr([vars(row) for row in caplog.records])


def test_mismatched_provider_message_is_never_processed(extraction, ports):
    ports.reader.read_message.return_value = EmailMessage(
        "other-message", (_PDF,)
    )

    with pytest.raises(EmailReaderError) as raised:
        extraction.run(**_IDENTITY)

    assert raised.value.code == "message_identity_mismatch"
    assert ports.settings.mock_calls == ports.storage.mock_calls == []
    ports.repository.save.assert_not_called()


@pytest.mark.parametrize(
    ("remaining", "uploads", "stage"),
    [
        ([9999], 0, "load_registration"),
        ([10000, 9999], 0, "load_statement_settings"),
        ([10000, 10000, 9999], 0, "resolve_pdf_destination"),
        ([10000, 10000, 10000, 9999], 0, "store_pdf"),
        ([10000, 10000, 10000, 10000, 9999], 1, "save_extraction_outcome"),
    ],
)
def test_deadline_halts_at_the_correct_write_boundary(
    extraction, ports, caplog, remaining, uploads, stage
):
    context = SimpleNamespace(
        get_remaining_time_in_millis=Mock(side_effect=remaining)
    )

    with pytest.raises(EmailReaderError) as raised:
        extraction.run(**_IDENTITY, context=context)

    assert raised.value.code == "insufficient_execution_time"
    assert ports.storage.put_pdf.call_count == uploads
    ports.repository.save.assert_not_called()
    assert caplog.records[-1].stage == stage


def test_invalid_pdf_filename_is_rejected_before_reading_bytes(
    extraction, ports
):
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"],
        (EmailAttachment("id", "..", "application/pdf"),),
    )

    extraction.run(**_IDENTITY)

    ports.reader.read_attachment.assert_not_called()
    ports.repository.save.assert_called_once_with(
        _IDENTITY,
        ExtractionResult(
            (), "invalid_attachment_filename", has_attachment=True
        ),
        expected_status=None,
    )


def test_exporter_requires_a_destination_bucket(ports):
    with pytest.raises(EmailReaderError) as raised:
        PdfAttachmentExporter(pdf=ports.pdf, storage=ports.storage, bucket="")

    assert raised.value.code == "invalid_extraction_configuration"


def test_later_transport_failure_reuses_destinations_on_retry(
    extraction, ports
):
    second = EmailAttachment("second-id", "another.pdf", "application/pdf")
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], (_PDF, second)
    )
    ports.storage.put_pdf.side_effect = [
        {"created": True},
        StorageError("s3_upload_failed"),
        {"created": False},
        {"created": True},
    ]

    with pytest.raises(StorageError) as raised:
        extraction.run(**_IDENTITY)

    assert raised.value.code == "s3_upload_failed"
    ports.repository.save.assert_not_called()
    assert ports.storage.put_pdf.call_count == 2

    extraction.run(**_IDENTITY)

    uploads = ports.storage.put_pdf.call_args_list
    assert uploads[:2] == uploads[2:]
    ports.repository.save.assert_called_once_with(
        _IDENTITY,
        ExtractionResult(
            tuple(upload.args[1] for upload in uploads[2:]),
            has_attachment=True,
        ),
        expected_status=None,
    )


@pytest.mark.parametrize(
    ("processing_type", "attachments", "reason"),
    [
        ("PDF", (), "processing_type_mismatch"),
        ("PDF", (_NON_PDF,), "processing_type_mismatch"),
        ("NOTIFICATION", (_PDF,), "processing_type_mismatch"),
        ("NOTIFICATION", (_NON_PDF,), "unsupported_notification_attachment"),
    ],
)
def test_registered_type_is_never_rerouted(
    extraction, ports, processing_type, attachments, reason
):
    ports.repository.load.return_value = ExtractionRegistration(
        "gmail", _LABEL, None, processing_type=processing_type
    )
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], attachments
    )

    result = extraction.run(**_IDENTITY)

    assert (result.status, result.error_code) == ("FAILED", reason)
    assert ports.storage.mock_calls == ports.settings.mock_calls == []


@pytest.mark.parametrize(
    "receipt",
    [
        {},
        {"thread_id": "thread"},
        {
            "thread_id": "thread",
            "received_at_utc": "2026-12-31T19:00:00",
            "received_at_local": "2026-12-31T19:00:00",
        },
        {
            "thread_id": "thread",
            "received_at_utc": "2026-12-31T19:00:00+00:00",
            "received_at_local": "2026-12-31T19:00:00+05:30",
        },
        {
            "received_at_utc": "2026-12-31T19:00:00+00:00",
            "received_at_local": "2027-01-01T00:30:00+05:30",
        },
    ],
)
def test_notification_requires_consistent_registration_metadata(
    extraction, ports, receipt
):
    ports.repository.load.return_value = ExtractionRegistration(
        "gmail", _LABEL, None, processing_type="NOTIFICATION", **receipt
    )
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], (), EmailContent("", "", "", "", ())
    )

    result = extraction.run(**_IDENTITY)

    assert result.error_code == "invalid_notification_registration"
    assert ports.storage.mock_calls == []
