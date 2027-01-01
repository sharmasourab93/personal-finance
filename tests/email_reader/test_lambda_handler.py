"""Exercise Lambda cold starts, event dispatch, and batch failure reporting."""

import importlib.util
import json
import logging
from pathlib import Path
from unittest.mock import Mock, call

import boto3
import pytest

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import ExtractionResult
from email_reader.email_discovery import EmailDiscovery
from email_reader.email_extraction import EmailExtraction
from email_reader.execution_context import ExecutionContext
from email_reader.extraction_queue import ExtractionQueue, read_extraction_task

_HANDLER = (
    Path(__file__).resolve().parents[2]
    / "personal_finance/email_reader/lambda_handler.py"
)
_QUEUE_ARN = "arn:aws:sqs:us-east-1:123456789012:extraction"
_QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/extraction"


def sqs_record(sqs_id="task-1", email_id="synthetic-email"):
    return {
        "eventSource": "aws:sqs",
        "eventSourceARN": _QUEUE_ARN,
        "messageId": sqs_id,
        "attributes": {"ApproximateReceiveCount": "3"},
        "body": json.dumps(
            {"connection_id": "synthetic-connection", "message_id": email_id}
        ),
    }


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
    discovery = Mock(spec=EmailDiscovery)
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

    assert module.lambda_handler(
        {"event_type": "EMAIL_DISCOVERY", "has_attachment": False}, None
    ) == {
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
    discovery = Mock(spec=EmailDiscovery)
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
            "configure_stream_dispatch",
        ),
        (
            "queue",
            "extraction_queue_not_configured",
            "configure_stream_dispatch",
        ),
    ],
)
def test_missing_explicit_dependencies_report_reason(
    lambda_module, stream_arn, stream_record, caplog, route, reason, stage
):
    context = ExecutionContext(
        stream_arn=stream_arn if route == "queue" else "",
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


def test_stream_queues_only_inserts_without_building_extraction(
    lambda_module, stream_arn, stream_record, monkeypatch, caplog
):
    monkeypatch.setenv("EMAIL_TRANSACTIONS_STREAM_ARN", stream_arn)
    monkeypatch.setenv("EMAIL_EXTRACTION_QUEUE_URL", _QUEUE_URL)
    build = Mock()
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

    build.assert_not_called()
    send = lambda_module._AWS_SESSION.client.return_value.send_message
    assert [request.kwargs["QueueUrl"] for request in send.call_args_list] == [
        _QUEUE_URL
    ] * 2
    assert [
        json.loads(request.kwargs["MessageBody"])
        for request in send.call_args_list
    ] == [
        {
            "event_type": "EMAIL_EXTRACTION",
            "connection_id": "synthetic-connection",
            "message_id": message_id,
        }
        for message_id in ("first", "second")
    ]
    assert "records=4 tasks_queued=2 skipped=2" in caplog.text


def test_warm_stream_invocations_reuse_sqs_client(
    lambda_module, stream_arn, stream_record, monkeypatch
):
    monkeypatch.setenv("EMAIL_TRANSACTIONS_STREAM_ARN", stream_arn)
    monkeypatch.setenv("EMAIL_EXTRACTION_QUEUE_URL", _QUEUE_URL)

    for _ in range(2):
        assert lambda_module.lambda_handler(
            {"Records": [stream_record()]}, None
        ) == {"batchItemFailures": []}

    assert [
        request.args[0]
        for request in lambda_module._AWS_SESSION.client.call_args_list
    ] == ["dynamodb", "sqs"]


def test_queue_client_initialization_failure_does_not_acknowledge_stream(
    lambda_module, stream_arn, stream_record, monkeypatch, caplog
):
    monkeypatch.setenv("EMAIL_TRANSACTIONS_STREAM_ARN", stream_arn)
    monkeypatch.setenv("EMAIL_EXTRACTION_QUEUE_URL", _QUEUE_URL)
    lambda_module._AWS_SESSION.client.side_effect = RuntimeError(
        "private-sdk-detail"
    )

    with pytest.raises(
        EmailReaderError, match="extraction_queue_initialization_failed"
    ):
        lambda_module.lambda_handler({"Records": [stream_record()]}, None)

    assert "private-sdk-detail" not in caplog.text


@pytest.mark.parametrize(
    ("failure_stage", "reason"),
    [
        ("decode_record", "unexpected_stream_source"),
        ("enqueue_extraction", "extraction_task_enqueue_failed"),
    ],
)
def test_stream_returns_first_failed_sequence_and_stops(
    lambda_module, stream_arn, stream_record, caplog, failure_stage, reason
):
    queue = Mock(spec=ExtractionQueue)
    bad = stream_record(
        message_id="private-message", sequence="private-sequence"
    )
    if failure_stage == "decode_record":
        bad["eventSourceARN"] = "private-unexpected-source"
    else:
        queue.send.side_effect = [None, EmailReaderError(reason)]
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
            extraction_queue=queue, stream_arn=stream_arn
        ),
    ) == {"batchItemFailures": [{"itemIdentifier": "private-sequence"}]}

    expected_calls = [
        call({"connection_id": "synthetic-connection", "message_id": "first"})
    ]
    if failure_stage == "enqueue_extraction":
        expected_calls.append(
            call(
                {
                    "connection_id": "synthetic-connection",
                    "message_id": "private-message",
                }
            )
        )
    assert queue.send.call_args_list == expected_calls
    assert (
        f"record_index=2 records=3 stage={failure_stage} reason={reason}"
        in caplog.text
    )
    assert "private-" not in caplog.text


@pytest.mark.parametrize("sequence", [None, 1, ""])
def test_failed_record_requires_a_string_sequence(
    lambda_module, stream_arn, stream_record, caplog, sequence
):
    queue = Mock(spec=ExtractionQueue)
    queue.send.side_effect = EmailReaderError("extraction_task_enqueue_failed")

    with pytest.raises(EmailReaderError) as failure:
        lambda_module.lambda_handler(
            {"Records": [stream_record(sequence=sequence)]},
            None,
            execution=ExecutionContext(
                extraction_queue=queue, stream_arn=stream_arn
            ),
        )

    assert failure.value.code == "invalid_stream_sequence_number"
    assert "record_index=1 stage=enqueue_extraction" in caplog.text


def test_non_mapping_record_after_valid_record_rejects_batch(
    lambda_module, stream_arn, stream_record
):
    queue = Mock(spec=ExtractionQueue)

    with pytest.raises(EmailReaderError) as failure:
        lambda_module.lambda_handler(
            {"Records": [stream_record(), None, stream_record()]},
            None,
            execution=ExecutionContext(
                extraction_queue=queue, stream_arn=stream_arn
            ),
        )

    assert failure.value.code == "invalid_stream_record"
    queue.send.assert_called_once()


def test_unexpected_failure_propagates_without_logging_payload(
    lambda_module, stream_arn, stream_record, caplog
):
    queue = Mock(spec=ExtractionQueue)
    original = RuntimeError("private-raw-exception")
    queue.send.side_effect = original

    with pytest.raises(RuntimeError) as failure:
        lambda_module.lambda_handler(
            {"Records": [stream_record()]},
            None,
            execution=ExecutionContext(
                extraction_queue=queue, stream_arn=stream_arn
            ),
        )

    assert failure.value is original
    assert "stage=run_stream_batch reason=RuntimeError" in caplog.text
    assert "private-" not in caplog.text


@pytest.mark.parametrize(
    ("execution", "reason"),
    [
        (ExecutionContext(), "extraction_queue_not_configured"),
        (
            ExecutionContext(extraction_queue_arn=_QUEUE_ARN),
            "extraction_not_configured",
        ),
    ],
)
def test_queue_requires_configured_source_and_extractor(
    lambda_module, execution, reason
):
    with pytest.raises(EmailReaderError, match=reason):
        lambda_module.lambda_handler(
            {"Records": [sqs_record()]}, None, execution=execution
        )


def test_queue_reports_only_failing_sqs_message_ids(lambda_module, caplog):
    extraction = Mock(spec=EmailExtraction)
    extraction.run.side_effect = [
        ExtractionResult((), error_code="pdf_password_invalid"),
        EmailReaderError("dynamodb_throttled"),
        RuntimeError("private-sdk-detail"),
        ExtractionResult(({"bucket": "bucket", "key": "statement.pdf"},)),
        ExtractionResult((), has_attachment=True),
        None,
    ]
    context = object()
    event = {
        "Records": [
            sqs_record(f"task-{idx}", f"email-{idx}") for idx in range(6)
        ]
    }

    response = lambda_module.lambda_handler(
        event,
        context,
        execution=ExecutionContext(
            extraction=extraction, extraction_queue_arn=_QUEUE_ARN
        ),
    )

    assert response == {
        "batchItemFailures": [
            {"itemIdentifier": f"task-{idx}"} for idx in range(3)
        ]
    }
    assert extraction.run.call_args_list == [
        call("synthetic-connection", f"email-{idx}", context)
        for idx in range(6)
    ]
    assert "pdf_password_invalid" in caplog.text
    assert "dynamodb_throttled" in caplog.text
    assert "private-sdk-detail" not in caplog.text
    lines = [
        json.loads(row.message)
        for row in caplog.records
        if row.message.startswith("{")
    ]
    assert lines[0] == {
        "event": "failure",
        "reason": "pdf_password_invalid",
        "item": "email-0",
        "attempt": 3,
    }
    assert [line["item"] for line in lines] == [
        f"email-{idx}" for idx in range(3)
    ]


@pytest.mark.parametrize("sqs_error", [None, RuntimeError("private-detail")])
def test_only_a_failed_task_is_released_for_a_quick_retry(
    lambda_module, monkeypatch, caplog, sqs_error
):
    monkeypatch.setenv("EMAIL_EXTRACTION_QUEUE_ARN", _QUEUE_ARN)
    monkeypatch.setenv("EMAIL_EXTRACTION_QUEUE_URL", _QUEUE_URL)
    client = Mock()
    client.change_message_visibility.side_effect = sqs_error
    lambda_module._build_extraction_queue.cache_clear()
    monkeypatch.setattr(
        lambda_module, "_AWS_SESSION", Mock(client=Mock(return_value=client))
    )
    extraction = Mock(spec=EmailExtraction)
    extraction.run.side_effect = [
        None,
        EmailReaderError("gmail_temporarily_unavailable"),
    ]
    monkeypatch.setattr(
        lambda_module, "build_email_extraction", Mock(return_value=extraction)
    )
    records = [
        sqs_record(name) | {"receiptHandle": f"private-{name}"}
        for name in ("done", "failed")
    ]

    response = lambda_module.lambda_handler({"Records": records}, None)

    # SQS still retries the task if the shorter timeout cannot be set.
    assert response == {"batchItemFailures": [{"itemIdentifier": "failed"}]}
    client.change_message_visibility.assert_called_once_with(
        QueueUrl=_QUEUE_URL,
        ReceiptHandle="private-failed",
        VisibilityTimeout=120,
    )
    assert ("retry was not shortened" in caplog.text) is bool(sqs_error)
    assert "private-" not in caplog.text
    lambda_module._build_extraction_queue.cache_clear()


@pytest.mark.parametrize(
    "replacement",
    [
        {"eventSourceARN": "private-wrong-queue"},
        {"body": "private-malformed-body"},
        {"body": None},
        {"body": "[]"},
        {"body": '{"connection_id":"account","message_id":" "}'},
    ],
)
def test_queue_rejects_invalid_tasks_without_provider_io(
    lambda_module, caplog, replacement
):
    extraction = Mock(spec=EmailExtraction)
    response = lambda_module.lambda_handler(
        {"Records": [sqs_record() | replacement]},
        None,
        execution=ExecutionContext(
            extraction=extraction, extraction_queue_arn=_QUEUE_ARN
        ),
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "task-1"}]}
    extraction.run.assert_not_called()
    assert "private-" not in caplog.text


def test_queue_cannot_acknowledge_a_record_without_sqs_message_id(
    lambda_module,
):
    extraction = Mock(spec=EmailExtraction)
    with pytest.raises(EmailReaderError, match="invalid_sqs_message_id"):
        lambda_module.lambda_handler(
            {"Records": [sqs_record(sqs_id=" ")]},
            None,
            execution=ExecutionContext(
                extraction=extraction, extraction_queue_arn=_QUEUE_ARN
            ),
        )
    extraction.run.assert_not_called()


@pytest.mark.parametrize("event_type", [None, "", "EMAIL_DISCOVERY", 1])
def test_extraction_task_rejects_another_event_type(event_type):
    record = {
        "eventSource": "aws:sqs",
        "eventSourceARN": "queue",
        "body": json.dumps(
            {
                "event_type": event_type,
                "connection_id": "connection",
                "message_id": "message",
            }
        ),
    }

    with pytest.raises(EmailReaderError, match="invalid_extraction_task"):
        read_extraction_task(record, "queue")
