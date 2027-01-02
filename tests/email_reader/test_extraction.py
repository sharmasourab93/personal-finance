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


def test_opted_in_pdf_selection(ports, extraction, monkeypatch, caplog):
    import re
    from dataclasses import replace

    from email_reader.core.attachment_selection import (
        PDF_RULES,
        AttachmentRule,
    )

    rules = tuple(
        AttachmentRule(
            "example.invalid",
            re.compile("synthetic"),
            re.compile(pattern),
            action,
        )
        for pattern, action in [
            (r"active.*", "PROCESS"),
            (r"omit.*", "EXCLUDE"),
        ]
    )
    monkeypatch.setitem(PDF_RULES, _LABEL, rules)
    ports.repository.load.return_value = replace(
        ports.repository.load.return_value,
        sender="test" + chr(64) + "example.invalid",
        subject="synthetic",
        processing_type="PDF",
    )
    parts = tuple(
        EmailAttachment(str(i), name + ".pdf", "application/pdf")
        for i, name in enumerate(["active1", "omit", "other", "active2"])
    )
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], parts
    )
    ports.settings.get_settings.return_value = StatementSettings(
        "test", "root/statements/investments/"
    )
    ports.pdf.unlock_pdf.side_effect = [
        PdfProcessingError("invalid_pdf"),
        b"ok",
        b"ok",
    ]
    result = extraction.run(**_IDENTITY)
    assert result.status == "FAILED"
    assert [o["action"] for o in result.attachment_outcomes] == [
        "FAILED",
        "EXCLUDE",
        "ARCHIVE",
        "PROCESS",
    ]
    assert (
        result.documents[-1]["key"]
        == "root/statements/investments/active2.pdf"
    )
    assert (
        result.documents[0]["key"]
        == "root/statements/investments/unsupported/other.pdf"
    )
    assert "private-" not in caplog.text
    assert "other.pdf" not in caplog.text


@pytest.mark.parametrize(
    ("path", "folder"),
    [
        ("root/statements", "root/statements/investments/2026/Jan"),
        (
            "root/statements/investments/zerodha",
            "root/statements/investments/zerodha/2026/Jan",
        ),
    ],
)
def test_coin_reservation_and_masked_logging(
    ports, extraction, monkeypatch, caplog, path, folder
):
    from dataclasses import replace

    from email_reader import email_extraction
    from email_reader.core.models import EmailBodyPart

    monkeypatch.setattr(email_extraction, "COIN_LABELS", {_LABEL})
    ports.repository.load.return_value = replace(
        ports.repository.load.return_value,
        processing_type="NOTIFICATION",
        thread_id="test",
        received_at_utc="2025-12-31T23:45:00Z",
        received_at_local="2026-01-01T05:15:00+05:30",
    )
    ports.settings.get_settings.return_value = StatementSettings(None, path)
    html = "<p>private-value</p><h1>Allotment success</h1><table><tr><th>Fund</th><th>Amount</th></tr><tr><td>A<br>B</td><td></td></tr></table>"
    content = EmailContent(
        "test" + chr(64) + "qmailer.zerodha.net",
        "",
        "Coin by Zerodha - Allotment report - 01-01-2026",
        "",
        (EmailBodyPart("text/html", html),),
        verified_domains=("zerodha.net",),
    )
    # The same email, but Gmail did not confirm who sent it.
    for verified in ((), ("example.com",), ("notzerodha.net",)):
        ports.reader.read_message.return_value = EmailMessage(
            _IDENTITY["message_id"],
            (),
            replace(content, verified_domains=verified),
        )
        result = extraction.run(**_IDENTITY)
        assert result.error_code == "unverified_notification_sender"
        ports.storage.put_metadata.assert_not_called()
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], (), content
    )
    result = extraction.run(**_IDENTITY)
    assert result.status == "COMPLETED"
    exported, target = ports.storage.put_metadata.call_args.args
    assert target["key"].rsplit("/", 1)[0] == folder
    assert exported["rows"] == [["A\nB", ""]]
    assert "private-value" not in str(exported) + caplog.text
    old = ports.repository.reserve_mail_export.call_args.args[1]
    ports.repository.load.return_value = replace(
        ports.repository.load.return_value, mail_export=old
    )
    assert extraction.run(**_IDENTITY).status == "COMPLETED"
    assert ports.repository.reserve_mail_export.call_count == 1
    assert ports.storage.put_metadata.call_args.args == (exported, target)
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], (), replace(content, subject="unrelated")
    )
    ports.repository.load.return_value = replace(
        ports.repository.load.return_value, mail_export=None
    )
    assert extraction.run(**_IDENTITY).status == "EXCLUDED"


@pytest.mark.parametrize(
    ("received", "status", "path", "folder"),
    [
        (
            "2026-08-12T16:10:30",
            "COMPLETED",
            "root/statements",
            "root/statements/investments/2026/Aug",
        ),
        (
            "2026-08-12T16:10:30",
            "COMPLETED",
            "root/statements/investments/Vested",
            "root/statements/investments/Vested/2026/Aug",
        ),
        # The older rows are typed by hand.
        ("2025-03-05T16:10:30", "EXCLUDED", "root/statements", None),
    ],
)
def test_vested_email_uses_its_configured_folder(
    ports, extraction, monkeypatch, caplog, received, status, path, folder
):
    from dataclasses import replace
    from datetime import datetime, timedelta

    from email_reader import email_extraction
    from tests.book_keeper import vested_samples

    monkeypatch.setattr(email_extraction, "VESTED_LABELS", {_LABEL})
    local = datetime.fromisoformat(received) + timedelta(hours=5, minutes=30)
    ports.repository.load.return_value = replace(
        ports.repository.load.return_value,
        processing_type="NOTIFICATION",
        thread_id="test",
        received_at_utc=received + "Z",
        received_at_local=local.isoformat() + "+05:30",
    )
    ports.settings.get_settings.return_value = StatementSettings(None, path)

    def run(content):
        ports.reader.read_message.return_value = EmailMessage(
            _IDENTITY["message_id"], (), content
        )
        return extraction.run(**_IDENTITY)

    result = run(vested_samples.order())
    assert result.status == status
    if status == "EXCLUDED":
        ports.storage.put_metadata.assert_not_called()
        return
    exported, target = ports.storage.put_metadata.call_args.args
    assert target["key"].rsplit("/", 1)[0] == folder
    assert exported["schema_version"] == "vested-v1"
    assert "Person" not in str(exported)
    assert "SMPL" not in caplog.text

    result = run(vested_samples.recurring("and 1 others "))
    assert result.status == "FAILED"
    assert result.error_code == "unrecognized_vested_layout"
    assert ports.storage.put_metadata.call_count == 1


def test_redemption_nested_tables_and_unrecognized_rows():
    from email_reader.core.models import EmailBodyPart
    from email_reader.file_processor.coin import export_table

    header = [
        "Fund",
        "Settl. type*",
        "Units",
        "Nav",
        "Amount",
        "Exit Load",
        "STT",
    ]
    table = (
        "<table><tr>"
        + "".join("<th>" + field + "</th>" for field in header)
        + "</tr><tr>"
        + "<td></td>" * 7
        + "</tr></table>"
    )
    processed = (
        "<p>Your mutual fund redemption has been\n processed successfully.</p>"
    )
    wrapper = (
        "<table><tr><td>"
        + table
        + "</td><td><table><tr><td>frame</td></tr></table></td></tr></table>"
    )
    wrapper, table = processed + wrapper, processed + table

    def parse(html):
        return export_table(
            EmailContent(
                "test" + chr(64) + "mailer.zerodha.com",
                "",
                # This sender prints two spaces before the date.
                "Coin by Zerodha - Redemption report -  01-01-2026",
                "",
                (EmailBodyPart("text/html", html),),
            )
        )

    assert parse(wrapper)["rows"] == [[""] * 7]
    for bad in [
        table + table,
        table.replace("STT", "Unknown"),
        table.replace("<td></td>", "", 1),
        table.replace("<td>", "<td colspan='2'>", 1),
        table[:-9],
        table.replace(processed, ""),
        "<h1>Redemption failed</h1>" + table,
    ]:
        with pytest.raises(EmailReaderError):
            parse(bad)


def test_weekly_funds_requires_all_three_signals(monkeypatch):
    from dataclasses import replace

    from email_reader.core.attachment_selection import (
        PDF_RULES,
        WEEKLY_FUNDS,
        select,
    )

    registration = ExtractionRegistration(
        "test",
        _LABEL,
        None,
        sender="test" + chr(64) + "reportsmailer.zerodha.net",
        subject="Weekly Account Statement for SAMPLE 2026-01-05 - 2026-01-10",
    )
    monkeypatch.setitem(PDF_RULES, _LABEL, (WEEKLY_FUNDS,))
    assert select(registration, "SAMPLE-funds.pdf")[0] == "PROCESS"
    assert select(registration, "SAMPLE-securities.pdf")[0] == "ARCHIVE"
    assert (
        select(replace(registration, subject="other"), "SAMPLE-funds.pdf")[0]
        == "ARCHIVE"
    )
    assert (
        select(replace(registration, sender=None), "SAMPLE-funds.pdf")[0]
        == "ARCHIVE"
    )
    assert (
        select(
            replace(registration, sender=registration.sender + ".invalid"),
            "SAMPLE-funds.pdf",
        )[0]
        == "ARCHIVE"
    )


@pytest.mark.parametrize(
    ("rule", "domain", "subject", "filename"),
    [
        (
            "CONTRACT_NOTE",
            "reportsmailer.zerodha.net",
            "Combined Equity Contract Note for SAMPLE - January 5, 2026",
            "05-01-2026-contract-notes_SAMPLE.pdf",
        ),
        (
            "CONTRACT_NOTE",
            "reportsmailer.zerodha.net",
            "Combined Equity Contract Note for SAMPLE - April 9, 2024",
            "09-04-2024-contract-notes_SAMPLE.pdf",
        ),
        (
            "WEEKLY_FUNDS_OLDER",
            "reportsmailer.zerodha.net",
            "Weekly Equity Statements for SAMPLE; "
            "period: 2024/04/08 - 2024/04/13",
            "weekly-account-statement_SAMPLE.pdf",
        ),
        (
            "CDSL_CAS",
            "cdslstatement.com",
            "CDSL Consolidated Account Statement (CAS) across Mutual Funds "
            "and Depositories for-JAN2026-123-1-1",
            "JAN2026_AB12_TXN.pdf",
        ),
        (
            "NPS_STATEMENT",
            "mailer.proteantech.in",
            "Monthly Transaction Statement of your NPS account for the "
            "period 01-Jan-2026 TO 31-Jan-2026",
            "123_Jan2026.pdf",
        ),
        (
            "NPS_STATEMENT",
            "mailer.proteantech.in",
            "Annual Transaction Statement of your NPS account for the "
            "period 01-Apr-2025 TO 31-Mar-2026",
            "123_Mar2026.pdf",
        ),
    ],
)
def test_statement_rules_need_sender_subject_and_filename(
    monkeypatch, rule, domain, subject, filename
):
    from dataclasses import replace

    from email_reader.core import attachment_selection as selection

    # One label holds the weekly ledger, the contract notes and other mail.
    rules = (selection.WEEKLY_FUNDS, getattr(selection, rule))
    monkeypatch.setitem(selection.PDF_RULES, _LABEL, rules)
    good = ExtractionRegistration(
        "test",
        _LABEL,
        None,
        sender="test" + chr(64) + domain,
        subject=subject,
    )
    assert selection.select(good, filename)[0] == "PROCESS"
    for changed, name in (
        (good, "margin-statement_SAMPLE.pdf"),
        (good, "weekly-securities-statement_SAMPLE.pdf"),
        (good, filename + ".exe"),
        (replace(good, subject="Daily Margin Statement for SAMPLE"), filename),
        (replace(good, sender="test" + chr(64) + "cdslindia.co.in"), filename),
        (replace(good, sender=good.sender + ".invalid"), filename),
    ):
        assert selection.select(changed, name)[0] == "ARCHIVE"


def test_each_investment_label_uses_its_own_rules():
    from email_reader.core import attachment_selection as selection
    from email_reader.email_discovery import _is_eligible
    from email_reader.file_processor.coin import COIN_LABELS
    from email_reader.file_processor.notification_processor import (
        notification_template,
    )
    from email_reader.file_processor.vested import VESTED_LABELS

    assert selection.PDF_RULES == {
        "Market/Brokers/Zerodha/Statements": (
            selection.WEEKLY_FUNDS,
            selection.WEEKLY_FUNDS_OLDER,
            selection.CONTRACT_NOTE,
        ),
        "Market/Brokers/CDSL": (selection.CDSL_CAS,),
        "IT/Retirals/NPS": (selection.NPS_STATEMENT,),
    }
    assert COIN_LABELS == {"Market/Brokers/Zerodha/Alerts"}
    assert VESTED_LABELS == {"Market/Brokers/Vested"}
    templates = [
        notification_template(label)
        for label in (*COIN_LABELS, *VESTED_LABELS)
    ]
    assert None not in templates and templates[0] is not templates[1]

    # Discovery scans these labels once their rows enable notifications.
    for label in (*COIN_LABELS, *VESTED_LABELS):
        row = {"Label_Name": label, "is_email_notif": True, "is_pdf": False}
        assert _is_eligible(row, has_attachment=False)


def test_the_cdsl_label_separates_statements_from_other_pdfs():
    from email_reader.core.attachment_selection import select

    registration = ExtractionRegistration(
        "test",
        "Market/Brokers/CDSL",
        None,
        sender="test" + chr(64) + "cdslstatement.com",
        subject="CDSL Consolidated Account Statement (CAS) across Mutual "
        "Funds and Depositories for-JAN2026-123-1-1",
    )
    assert select(registration, "JAN2026_AB12_TXN.pdf")[0] == "PROCESS"
    assert select(registration, "newsletter.pdf")[0] == "ARCHIVE"


def test_legacy_row_does_not_bypass_coin_policy(
    ports, extraction, monkeypatch
):
    from email_reader import email_extraction

    monkeypatch.setattr(email_extraction, "COIN_LABELS", {_LABEL})
    ports.reader.read_message.return_value = EmailMessage(
        _IDENTITY["message_id"], ()
    )
    result = extraction.run(**_IDENTITY)
    assert result.status == "FAILED"
    assert result.error_code == "processing_type_mismatch"
    ports.storage.put_metadata.assert_not_called()


@pytest.mark.parametrize(
    "prefix",
    [
        None,
        "root/statements/bank",
        "root/archive/investments",
        "root/statements/investments/unsupported",
    ],
)
def test_no_export_outside_the_investments_path(
    ports, extraction, monkeypatch, prefix
):
    import re
    from dataclasses import replace

    from email_reader.core.attachment_selection import (
        PDF_RULES,
        AttachmentRule,
    )

    rule = AttachmentRule(
        "example.invalid", re.compile("test"), re.compile(".*"), "PROCESS"
    )
    monkeypatch.setitem(PDF_RULES, _LABEL, (rule, rule))
    ports.repository.load.return_value = replace(
        ports.repository.load.return_value,
        sender="test" + chr(64) + "example.invalid",
        subject="test",
        processing_type="PDF",
    )
    ports.settings.get_settings.return_value = StatementSettings(None, prefix)
    result = extraction.run(**_IDENTITY)
    assert result.status == "FAILED"
    assert result.error_code == "invalid_statement_s3_prefix"
    ports.reader.read_attachment.assert_not_called()
    ports.storage.put_pdf.assert_not_called()
