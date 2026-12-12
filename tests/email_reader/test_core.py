"""Check small public contracts and logging privacy in the shared core."""

import logging
from unittest.mock import Mock

import pytest

from email_reader.core.errors import (
    AuthorizationError,
    EmailReaderError,
    ExtractionError,
    PersistenceNotConfiguredError,
    StreamBatchError,
)
from email_reader.core.logging import configure_logging
from email_reader.core.models import (
    DiscoveredEmail,
    DocumentRoute,
    EmailAttachment,
    EmailMessage,
    ExtractionRegistration,
    ExtractionResult,
    StatementSettings,
)
from email_reader.core.observability import log_stage_failure
from email_reader.core.reader_registry import EmailReaderRegistry


def test_registry_normalizes_names_and_keeps_independent_adapters():
    first, second = Mock(), Mock()
    registry = EmailReaderRegistry({" Gmail ": first})
    registry.register("another", second)

    assert registry.resolve("gMAil") is first
    assert registry.resolve(" ANOTHER ") is second


@pytest.mark.parametrize(
    ("operation", "name", "reason"),
    [
        ("resolve", 5, "invalid_email_provider"),
        ("resolve", "unavailable", "unsupported_email_provider"),
        ("register", 5, "invalid_email_provider"),
        ("register", " ", "invalid_email_provider"),
        ("register", " GMAIL ", "duplicate_email_provider"),
    ],
)
def test_registry_rejects_invalid_or_existing_providers(
    operation, name, reason
):
    reader = Mock()
    registry = EmailReaderRegistry({"gmail": reader})

    with pytest.raises(EmailReaderError) as failure:
        if operation == "resolve":
            registry.resolve(name)
        else:
            registry.register(name, Mock())

    assert failure.value.code == reason
    assert registry.resolve("gmail") is reader


@pytest.mark.parametrize(
    ("filename", "content_type", "expected"),
    [
        ("no-extension", " Application/PDF; version=1.7", True),
        ("Report.PdF", "application/octet-stream", True),
        ("Report.pdf.exe", "application/octet-stream", False),
        ("document.pdf.tmp", "text/plain", False),
    ],
)
def test_pdf_selection_uses_mime_type_or_final_filename_suffix(
    filename, content_type, expected
):
    assert (
        EmailAttachment("private-id", filename, content_type).is_pdf
        is expected
    )


@pytest.mark.parametrize(
    ("documents", "reason", "status"),
    [
        ((), None, "NO_PDF"),
        (({"bucket": "a", "key": "b"},), None, "COMPLETED"),
        ((), "invalid_pdf", "FAILED"),
        (({"bucket": "a", "key": "b"},), "invalid_pdf", "FAILED"),
    ],
)
def test_extraction_status_preserves_terminal_error_with_partial_output(
    documents, reason, status
):
    assert ExtractionResult(documents, reason).status == status


def test_diagnostic_reprs_hide_private_metadata_and_passwords():
    token = "private-value"
    attachment = EmailAttachment(token, token, token, token)
    sensitive_values = [
        attachment,
        EmailMessage(token, (attachment,)),
        StatementSettings(token, token),
        ExtractionRegistration("gmail", token, None),
        ExtractionResult(({"bucket": token, "key": token},)),
        DocumentRoute(token, token, token, token, token),
        DiscoveredEmail(
            token, token, token, token, token, (token,), True, {"name": token}
        ),
    ]

    assert token not in repr(sensitive_values)


def test_logging_preserves_existing_root_handlers(monkeypatch):
    package_logger = logging.getLogger("email_reader")
    root = logging.getLogger()
    handlers = list(root.handlers)
    monkeypatch.setattr(package_logger, "level", package_logger.level)

    configure_logging(logging.DEBUG)

    assert package_logger.getEffectiveLevel() == logging.DEBUG
    assert root.handlers == handlers


@pytest.mark.parametrize("level", [None, logging.INFO])
def test_configure_logging_prints_to_console_when_no_host_handler(
    monkeypatch, capsys, level
):
    root = logging.getLogger()
    package_logger = logging.getLogger("email_reader")
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(package_logger, "level", package_logger.level)

    if level is None:
        configure_logging()
    else:
        configure_logging(level)
    package_logger.debug("capture-console-debug")
    package_logger.info("capture-console-info")

    assert len(root.handlers) == 1
    output = capsys.readouterr().err
    assert "INFO email_reader capture-console-info" in output
    assert ("DEBUG email_reader capture-console-debug" in output) == (
        level is None
    )


@pytest.mark.parametrize(
    ("exception", "reason"),
    [
        (EmailReaderError("safe_reason"), "safe_reason"),
        (RuntimeError("private-error-details"), "unexpected_error"),
    ],
)
def test_stage_failure_keeps_exception_identity_and_safe_context(
    caplog, exception, reason
):
    logger = logging.getLogger("email_reader.core.observability")

    with pytest.raises(type(exception)) as failure:
        with log_stage_failure(logger, "test_stage", page=2):
            raise exception

    assert failure.value is exception
    (record,) = caplog.records
    assert record.stage == "test_stage"
    assert record.event == "stage_failed"
    assert record.reason == reason
    assert record.page == 2
    assert record.exc_info is None
    assert "private-error-details" not in caplog.text


def test_successful_stage_does_not_log_failure(caplog):
    logger = logging.getLogger("email_reader.core.observability")

    with log_stage_failure(logger, "success"):
        pass

    assert not caplog.records


@pytest.mark.parametrize(
    ("error", "diagnostic"),
    [
        (AuthorizationError("oauth_rejected"), "oauth_rejected"),
        (PersistenceNotConfiguredError(), "persistence_not_configured"),
    ],
)
def test_public_errors_provide_stable_diagnostics(error, diagnostic):
    assert error.code == diagnostic
    assert str(error) == f"Email Reader operation failed [reason={diagnostic}]"


def test_errors_expose_retry_payload_only_as_explicit_data():
    retry_payload = {"sequence": "private-sequence"}
    extraction = ExtractionError("persistence_failed", retry_payload)
    stream = StreamBatchError([retry_payload])

    assert extraction.result is retry_payload
    assert stream.failures == [retry_payload]
    for error in (extraction, stream):
        assert "private-sequence" not in str(error)
        assert "private-sequence" not in repr(error)
