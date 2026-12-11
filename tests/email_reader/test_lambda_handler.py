"""Exercise Lambda cold starts, event dispatch, and batch failure reporting."""

import importlib.util
import logging
from pathlib import Path
from unittest.mock import Mock, call

import boto3
import pytest

from email_reader.core.errors import EmailReaderError
from email_reader.execution_context import ExecutionContext

_HANDLER = (
    Path(__file__).resolve().parents[2] / "email_reader" / "lambda_handler.py"
)


@pytest.fixture
def load_lambda(monkeypatch):
    for name in (
        "email_reader",
        "botocore",
        "botocore.auth",
        "botocore.endpoint",
        "botocore.parsers",
    ):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "level", logger.level)

    def load(session_factory):
        spec = importlib.util.spec_from_file_location(
            "email_reader.lambda_handler", _HANDLER
        )
        module = importlib.util.module_from_spec(spec)
        with monkeypatch.context() as patch:
            patch.setattr(boto3, "Session", session_factory)
            spec.loader.exec_module(module)
        return module

    return load


@pytest.fixture
def lambda_module(load_lambda):
    return load_lambda(Mock())


def test_cold_start_reuses_dynamodb_client_on_warm_invocations(
    load_lambda, monkeypatch
):
    session_factory = Mock()
    module = load_lambda(session_factory)
    session = session_factory.return_value
    discovery = Mock()
    event = {"event_type": "EMAIL_DISCOVERY", "label": "selected"}
    context = object()
    discovery.run.return_value = {"labels": []}
    build_discovery = Mock(return_value=discovery)
    build_extraction = Mock()
    monkeypatch.setattr(module, "build_email_discovery", build_discovery)
    monkeypatch.setattr(module, "build_email_extraction", build_extraction)

    for _ in range(2):
        assert module.lambda_handler(event, context) == {"labels": []}

    session_factory.assert_called_once_with()
    session.client.assert_called_once()
    args, kwargs = session.client.call_args
    assert args == ("dynamodb",)
    config = kwargs["config"]
    assert config.connect_timeout == 5
    assert config.read_timeout == 15
    assert config.retries == {"mode": "standard", "total_max_attempts": 3}
    assert config.tcp_keepalive is True
    assert build_discovery.call_args_list == [
        call(dynamodb=module._EMAIL_DYNAMODB, aws_session=session),
        call(dynamodb=module._EMAIL_DYNAMODB, aws_session=session),
    ]
    assert discovery.run.call_args_list == [call(event, context)] * 2
    build_extraction.assert_not_called()


def test_discovery_handler_uses_its_cloudformation_environment_without_s3(
    load_lambda, monkeypatch
):
    session_factory = Mock()
    session = session_factory.return_value
    client = session.client.return_value
    client.scan.return_value = {"Items": [], "Count": 0, "ScannedCount": 0}
    monkeypatch.setenv("GMAIL_CONNECTION_ID", "account")
    monkeypatch.setenv("DYNAMODB_LABELS_TABLE_NAME", "Labels")
    monkeypatch.setenv(
        "DYNAMODB_EMAIL_TRANSACTIONS_TABLE_NAME", "Transactions"
    )
    monkeypatch.delenv("EMAIL_EXTRACTION_BUCKET", raising=False)
    monkeypatch.delenv("EMAIL_TRANSACTIONS_STREAM_ARN", raising=False)
    module = load_lambda(session_factory)

    assert module.lambda_handler({"event_type": "EMAIL_DISCOVERY"}, None) == {
        "status": "COMPLETED",
        "connection_id": "account",
        "labels": [],
    }

    session.client.assert_called_once()
    assert session.client.call_args.args == ("dynamodb",)
    client.scan.assert_called_once_with(TableName="Labels")


@pytest.mark.parametrize("failure_at", ["session", "client"])
def test_cold_start_failure_is_sanitized(load_lambda, caplog, failure_at):
    factory = Mock()
    target = (
        factory if failure_at == "session" else factory.return_value.client
    )
    target.side_effect = RuntimeError("private-endpoint-or-secret")

    with pytest.raises(EmailReaderError) as failure:
        load_lambda(factory)

    assert failure.value.code == "dynamodb_initialization_failed"
    assert failure.value.__suppress_context__ is True
    assert "error_type=RuntimeError" in caplog.text
    assert "private-endpoint-or-secret" not in caplog.text


@pytest.mark.parametrize(
    ("event", "stage"),
    [
        (None, "validate_event"),
        ([], "validate_event"),
        ({"event_type": "UNKNOWN"}, "validate_event"),
        ({"Records": {}}, "validate_event"),
        ({"Records": [None]}, "validate_stream"),
        ({"Records": [{"dynamodb": []}]}, "validate_stream"),
    ],
)
def test_invalid_events_never_compose_adapters(
    lambda_module, monkeypatch, caplog, event, stage
):
    discovery, extraction = Mock(), Mock()
    monkeypatch.setattr(lambda_module, "build_email_discovery", discovery)
    monkeypatch.setattr(lambda_module, "build_email_extraction", extraction)

    with pytest.raises(ValueError, match="Unsupported event type"):
        lambda_module.lambda_handler(event, None)

    discovery.assert_not_called()
    extraction.assert_not_called()
    assert f"stage={stage} reason=ValueError" in caplog.text


def test_empty_stream_does_not_read_configuration(lambda_module, monkeypatch):
    monkeypatch.delenv("EMAIL_TRANSACTIONS_STREAM_ARN", raising=False)
    build = Mock()
    monkeypatch.setattr(lambda_module, "build_email_extraction", build)

    assert lambda_module.lambda_handler({"Records": []}, None) == {
        "batchItemFailures": []
    }

    build.assert_not_called()


def test_explicit_discovery_is_used_without_runtime_factory(
    lambda_module, monkeypatch
):
    build = Mock()
    monkeypatch.setattr(lambda_module, "build_email_discovery", build)
    event = {"event_type": "EMAIL_DISCOVERY"}
    discovery = Mock()
    context = object()

    result = lambda_module.lambda_handler(
        event, context, execution=ExecutionContext(discovery=discovery)
    )

    assert result is discovery.run.return_value
    discovery.run.assert_called_once_with(event, context)
    build.assert_not_called()


@pytest.mark.parametrize(
    ("route", "reason", "stage"),
    [
        ("discovery", "discovery_not_configured", "configure_discovery"),
        (
            "stream_arn",
            "transaction_stream_not_configured",
            "configure_extraction",
        ),
        ("extraction", "extraction_not_configured", "configure_extraction"),
    ],
)
def test_missing_explicit_dependencies_report_reason(
    lambda_module, stream_arn, stream_record, caplog, route, reason, stage
):
    context = ExecutionContext(
        stream_arn=stream_arn if route == "extraction" else "",
    )
    event = (
        {"event_type": "EMAIL_DISCOVERY"}
        if route == "discovery"
        else {"Records": [stream_record()]}
    )

    with pytest.raises(EmailReaderError) as failure:
        lambda_module.lambda_handler(event, None, execution=context)

    assert failure.value.code == reason
    assert f"stage={stage} reason={reason}" in caplog.text


def test_stream_uses_configured_arn_and_only_delivers_inserts(
    lambda_module, stream_arn, stream_record, monkeypatch, caplog
):
    monkeypatch.setenv("EMAIL_TRANSACTIONS_STREAM_ARN", stream_arn)
    extraction = Mock()
    build = Mock(return_value=extraction)
    monkeypatch.setattr(lambda_module, "build_email_extraction", build)
    caplog.set_level(logging.INFO, logger="email_reader")
    context = object()
    event = {
        "Records": [
            stream_record("MODIFY"),
            stream_record(message_id="first"),
            stream_record("REMOVE"),
            stream_record(message_id="second"),
        ]
    }

    assert lambda_module.lambda_handler(event, context) == {
        "batchItemFailures": []
    }

    build.assert_called_once_with(
        dynamodb=lambda_module._EMAIL_DYNAMODB,
        aws_session=lambda_module._AWS_SESSION,
    )
    assert extraction.run.call_args_list == [
        call("synthetic-connection", "first", context),
        call("synthetic-connection", "second", context),
    ]
    assert "records=4 inserts_processed=2 skipped=2" in caplog.text


@pytest.mark.parametrize(
    ("failure_stage", "reason"),
    [
        ("decode_record", "unexpected_stream_source"),
        ("extract_email", "dynamodb_throttled"),
    ],
)
def test_stream_returns_first_failed_sequence_and_stops(
    lambda_module, stream_arn, stream_record, caplog, failure_stage, reason
):
    extraction = Mock()
    bad = stream_record(
        message_id="private-message", sequence="private-sequence"
    )
    if failure_stage == "decode_record":
        bad["eventSourceARN"] = "private-unexpected-source"
    else:
        extraction.run.side_effect = [None, EmailReaderError(reason)]
    event = {
        "Records": [
            stream_record(message_id="first"),
            bad,
            stream_record(message_id="not-reached", sequence="300"),
        ]
    }
    context = object()

    assert lambda_module.lambda_handler(
        event,
        context,
        execution=ExecutionContext(
            extraction=extraction, stream_arn=stream_arn
        ),
    ) == {"batchItemFailures": [{"itemIdentifier": "private-sequence"}]}

    expected_calls = [call("synthetic-connection", "first", context)]
    if failure_stage == "extract_email":
        expected_calls.append(
            call("synthetic-connection", "private-message", context)
        )
    assert extraction.run.call_args_list == expected_calls
    assert (
        f"record_index=2 records=3 stage={failure_stage} reason={reason}"
        in caplog.text
    )
    assert "private-" not in caplog.text


@pytest.mark.parametrize("sequence", [None, 1, ""])
def test_failed_record_requires_a_string_sequence(
    lambda_module, stream_arn, stream_record, caplog, sequence
):
    extraction = Mock()
    extraction.run.side_effect = EmailReaderError("dynamodb_throttled")

    with pytest.raises(EmailReaderError) as failure:
        lambda_module.lambda_handler(
            {"Records": [stream_record(sequence=sequence)]},
            None,
            execution=ExecutionContext(
                extraction=extraction, stream_arn=stream_arn
            ),
        )

    assert failure.value.code == "invalid_stream_sequence_number"
    assert "record_index=1 stage=extract_email" in caplog.text


def test_non_mapping_record_after_valid_record_rejects_batch(
    lambda_module, stream_arn, stream_record
):
    extraction = Mock()

    with pytest.raises(EmailReaderError) as failure:
        lambda_module.lambda_handler(
            {"Records": [stream_record(), None, stream_record()]},
            None,
            execution=ExecutionContext(
                extraction=extraction, stream_arn=stream_arn
            ),
        )

    assert failure.value.code == "invalid_stream_record"
    extraction.run.assert_called_once()


def test_unexpected_failure_propagates_without_logging_payload(
    lambda_module, stream_arn, stream_record, caplog
):
    extraction = Mock()
    original = RuntimeError("private-raw-exception")
    extraction.run.side_effect = original

    with pytest.raises(RuntimeError) as failure:
        lambda_module.lambda_handler(
            {"Records": [stream_record()]},
            None,
            execution=ExecutionContext(
                extraction=extraction, stream_arn=stream_arn
            ),
        )

    assert failure.value is original
    assert "stage=run_stream_batch reason=RuntimeError" in caplog.text
    assert "private-" not in caplog.text
