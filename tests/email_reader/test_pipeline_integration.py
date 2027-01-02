"""Exercise adapter composition with synthetic Google and AWS transports."""

import base64
import hashlib
import importlib.util
import json
import logging
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import boto3
import pytest
from botocore.exceptions import ClientError
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject

from aws_mocks import aws_client
from email_reader.core.models import EmailAttachment, EmailMessage
from email_reader.dynamodb import EmailReaderDynamoDBApi
from email_reader.email_discovery import EmailDiscovery
from email_reader.gmail import GmailReader
from notification_samples import SAMPLES, expected_body

_STREAM_ARN = "arn:aws:dynamodb:ap-south-1:123456789012:table/EmailTransactions/stream/fixture"
_QUEUE_ARN = "arn:aws:sqs:ap-south-1:123456789012:fixture-extraction"
_QUEUE_URL = (
    "https://sqs.ap-south-1.amazonaws.com/123456789012/fixture-extraction"
)
_LABEL = "Bank/Example/Statements"
# Two seconds after the 90 days that a scan looks back.
_CHECKPOINT = 90 * 24 * 60 * 60 * 1000 + 2000
_BANK_PREFIX = "fixture/statements/bank/Example/"
_PASSWORD = "fixture-password"
_SETTINGS = {
    "DYNAMODB_LABELS_TABLE_NAME": "Labels",
    "DYNAMODB_EMAIL_TRANSACTIONS_TABLE_NAME": "EmailTransactions",
    "EMAIL_TRANSACTIONS_STREAM_ARN": _STREAM_ARN,
    "EMAIL_EXTRACTION_QUEUE_ARN": _QUEUE_ARN,
    "EMAIL_EXTRACTION_QUEUE_URL": _QUEUE_URL,
    "GMAIL_CONNECTION_ID": "default",
    "STATEMENT_PASSWORDS_REFERENCE": "/fixture/statements",
    "EMAIL_EXTRACTION_BUCKET": "fixture-bucket",
}


def stream_record(name="INSERT", sequence="42"):
    return {
        "eventSource": "aws:dynamodb",
        "eventSourceARN": _STREAM_ARN,
        "eventName": name,
        "dynamodb": {
            "Keys": {
                "connection_id": {"S": "default"},
                "message_id": {"S": "email-id"},
            },
            "SequenceNumber": sequence,
        },
    }


def queue_record(message_id="task-42", *, body=None):
    return {
        "eventSource": "aws:sqs",
        "eventSourceARN": _QUEUE_ARN,
        "messageId": message_id,
        "body": (
            body
            if body is not None
            else json.dumps(
                {"connection_id": "default", "message_id": "email-id"}
            )
        ),
    }


def encrypted_pdf(password, *, metadata_filter=None):
    with PdfWriter() as writer, BytesIO() as output:
        writer.add_blank_page(width=200, height=200)
        writer.add_metadata({"/Title": "Fixture statement"})
        if metadata_filter:
            writer.xmp_metadata = b"<fixture/>"
            metadata = writer.root_object["/Metadata"]
            metadata[NameObject("/Filter")] = NameObject(metadata_filter)
        writer.encrypt(password, algorithm="AES-256")
        writer.write(output)
        return output.getvalue()


def email_message(filename="Bank Statement.pdf"):
    attachment = EmailAttachment("pdf-id", filename, "application/pdf")
    return EmailMessage("email-id", (attachment,))


def label_rows(label, path, **fields):
    """The label table with one row, as DynamoDB returns it."""
    row = {
        "connection_id": {"S": "default"},
        "label_id": {"S": "watched"},
        "Label_Name": {"S": label},
        **fields,
    }
    if path is not None:
        row["s3_path"] = {"S": path}
    return {"Items": [row], "Count": 1, "ScannedCount": 1}


def parameter_response(settings):
    return {"Parameter": {"Value": json.dumps(settings)}}


@pytest.fixture(scope="module")
def statement_pdf():
    return encrypted_pdf(_PASSWORD)


@pytest.fixture
def aws_clients():
    return SimpleNamespace(
        **{
            service: aws_client(service)
            for service in ("dynamodb", "s3", "sqs", "ssm")
        }
    )


@pytest.fixture
def lambda_handler(aws_clients, monkeypatch):
    session = Mock(spec=boto3.Session)
    session.client.side_effect = lambda service, **kwargs: getattr(
        aws_clients, service
    )
    aws_clients.dynamodb.get_item.return_value = {
        "Item": {"selected_label": {"S": _LABEL}, "provider": {"S": "gmail"}}
    }
    aws_clients.dynamodb.update_item.return_value = {}
    aws_clients.ssm.get_parameter.return_value = parameter_response(
        {_LABEL: _PASSWORD}
    )
    aws_clients.dynamodb.scan.return_value = label_rows(_LABEL, _BANK_PREFIX)
    for key, value in _SETTINGS.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("boto3.Session", Mock(return_value=session))
    logger_names = (
        "email_reader",
        "botocore",
        "botocore.auth",
        "botocore.endpoint",
        "botocore.parsers",
    )
    levels = {name: logging.getLogger(name).level for name in logger_names}
    handler_path = (
        Path(__file__).resolve().parents[2]
        / "personal_finance"
        / "email_reader"
        / "lambda_handler.py"
    )
    spec = importlib.util.spec_from_file_location(
        "email_reader_pipeline_test_handler", handler_path
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        yield module.lambda_handler
    finally:
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)


@pytest.fixture
def gmail_reads(monkeypatch, statement_pdf):
    read_message = Mock(return_value=email_message())
    read_attachment = Mock(return_value=statement_pdf)
    monkeypatch.setattr(GmailReader, "read_message", read_message)
    monkeypatch.setattr(GmailReader, "read_attachment", read_attachment)
    return SimpleNamespace(message=read_message, attachment=read_attachment)


def update_values(aws_clients):
    return aws_clients.dynamodb.update_item.call_args.kwargs[
        "ExpressionAttributeValues"
    ].values()


def assert_upload_is_unlocked(upload):
    pdf = PdfReader(BytesIO(upload["Body"]))
    assert not pdf.is_encrypted
    assert len(pdf.pages) == 1
    assert pdf.metadata.title == "Fixture statement"


@pytest.fixture
def transaction_mail(monkeypatch):
    payload = {
        "id": "email-id",
        "internalDate": "1796083200000",
        "payload": {
            "mimeType": "text/html",
            "headers": [
                {"name": "From", "value": "Bank <alerts@example.com>"},
                {"name": "To", "value": "account@example.net"},
                {"name": "Subject", "value": "Synthetic alert"},
            ],
            "body": {
                "data": base64.urlsafe_b64encode(
                    b"<p>Example debit: 42</p>"
                ).decode(),
            },
        },
    }
    read = Mock(return_value=payload)
    monkeypatch.setattr(GmailReader, "_get_message_payload", read)
    monkeypatch.setattr(
        GmailReader, "read_attachment", Mock(side_effect=AssertionError)
    )
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(
        2026, 12, 31, 23, 59, tzinfo=timezone.utc
    )
    monkeypatch.setattr("email_reader.email_extraction.datetime", clock)
    return clock


def test_transaction_retry_keeps_json_key_and_bytes_across_month_boundary(
    lambda_handler, aws_clients, transaction_mail, caplog
):
    row = aws_clients.dynamodb.get_item.return_value["Item"]
    row["has_attachment"] = {"BOOL": False}
    fail_status = True

    def update(**request):
        nonlocal fail_status
        names = request["ExpressionAttributeNames"]
        values = request["ExpressionAttributeValues"]
        if names["#field0"] == "mail_export":
            assert (
                "attribute_not_exists(#check1)"
                in request["ConditionExpression"]
            )
            assert names["#check1"] == "mail_export"
            row["mail_export"] = values[":value0"]
        elif fail_status:
            fail_status = False
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException"}},
                "UpdateItem",
            )
        else:
            row["extraction_status"] = values[":value0"]
        return {}

    aws_clients.dynamodb.update_item.side_effect = update
    aws_clients.s3.put_object.side_effect = [
        {},
        ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject"),
    ]
    event = {"Records": [queue_record()]}

    assert lambda_handler(event, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }
    assert "extraction_status" not in row
    first_upload = aws_clients.s3.put_object.call_args.kwargs
    aws_clients.s3.head_object.return_value = {
        "Metadata": first_upload["Metadata"],
        "ContentType": "application/json",
    }
    transaction_mail.now.return_value = datetime(
        2027, 1, 1, tzinfo=timezone.utc
    )
    aws_clients.dynamodb.scan.return_value = label_rows(
        _LABEL, "different-prefix"
    )

    assert lambda_handler(event, None) == {"batchItemFailures": []}

    transaction_mail.now.assert_called_once_with(timezone.utc)
    aws_clients.dynamodb.scan.assert_called_once()
    assert aws_clients.s3.put_object.call_count == 2
    assert aws_clients.s3.put_object.call_args.kwargs == first_upload
    assert first_upload["Key"].startswith(
        _BANK_PREFIX + "transactions/2026/Dec/"
    )
    assert first_upload["Key"].endswith(".json")
    assert first_upload["ContentType"] == "application/json"
    assert first_upload["IfNoneMatch"] == "*"
    assert json.loads(first_upload["Body"]) == {
        "schema_version": 1,
        "message_id": "email-id",
        "from": "alerts@example.com",
        "to": ["account@example.net"],
        "subject": "Synthetic alert",
        "received_at": "2026-12-01T00:00:00.000+00:00",
        "processed_at": "2026-12-31T23:59:00.000+00:00",
        "body": "Example debit: 42",
    }
    assert row["extraction_status"] == {"S": "COMPLETED"}
    assert {"BOOL": False} in update_values(aws_clients)
    assert {
        "L": [
            {
                "M": {
                    "bucket": {"S": first_upload["Bucket"]},
                    "key": {"S": first_upload["Key"]},
                }
            }
        ]
    } in update_values(aws_clients)
    assert "Example debit" not in caplog.text
    assert "alerts@example.com" not in caplog.text


def test_transaction_upload_failure_retries_without_saving_completion(
    lambda_handler, aws_clients, transaction_mail
):
    aws_clients.s3.put_object.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied"}}, "PutObject"
    )

    assert lambda_handler({"Records": [queue_record()]}, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }

    aws_clients.dynamodb.update_item.assert_called_once()
    assert (
        aws_clients.dynamodb.update_item.call_args.kwargs[
            "ExpressionAttributeNames"
        ]["#field0"]
        == "mail_export"
    )


def test_transaction_losing_reservation_race_retries_using_winners_destination(
    lambda_handler, aws_clients, transaction_mail
):
    row = aws_clients.dynamodb.get_item.return_value["Item"]
    winner_key = _BANK_PREFIX + "transactions/2026/Dec/winner.json"

    def reserve(**request):
        row["mail_export"] = {
            "M": {
                "processed_at": {"S": "2026-12-30T01:00:00.000+00:00"},
                "destination": {
                    "M": {
                        "bucket": {"S": "fixture-bucket"},
                        "key": {"S": winner_key},
                    }
                },
            }
        }
        raise ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException"}},
            "UpdateItem",
        )

    aws_clients.dynamodb.update_item.side_effect = reserve
    event = {"Records": [queue_record()]}

    assert lambda_handler(event, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }
    aws_clients.s3.put_object.assert_not_called()

    aws_clients.dynamodb.update_item.side_effect = None
    assert lambda_handler(event, None) == {"batchItemFailures": []}
    upload = aws_clients.s3.put_object.call_args.kwargs
    assert upload["Key"] == winner_key
    assert (
        json.loads(upload["Body"])["processed_at"]
        == "2026-12-30T01:00:00.000+00:00"
    )
    assert {"S": "COMPLETED"} in update_values(aws_clients)


def test_transaction_rejects_conflicting_s3_object_without_marking_completion(
    lambda_handler, aws_clients, transaction_mail, caplog
):
    aws_clients.s3.put_object.side_effect = ClientError(
        {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
    )
    aws_clients.s3.head_object.return_value = {
        "Metadata": {"sha256": "another-document"},
        "ContentType": "application/json",
    }

    assert lambda_handler({"Records": [queue_record()]}, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }
    aws_clients.s3.put_object.assert_called_once()
    assert aws_clients.s3.put_object.call_args.kwargs["IfNoneMatch"] == "*"
    aws_clients.dynamodb.update_item.assert_called_once()
    assert "s3_object_conflict" in caplog.text
    assert "another-document" not in caplog.text


def test_queue_stores_readable_pdf_with_unsupported_xmp_filter(
    lambda_handler, aws_clients, gmail_reads, caplog
):
    gmail_reads.attachment.return_value = encrypted_pdf(
        _PASSWORD, metadata_filter="/UnsupportedFixtureFilter"
    )

    assert lambda_handler({"Records": [queue_record()]}, None) == {
        "batchItemFailures": []
    }

    upload = aws_clients.s3.put_object.call_args.kwargs
    assert_upload_is_unlocked(upload)
    assert PdfReader(BytesIO(upload["Body"])).xmp_metadata is None
    assert {"S": "COMPLETED"} in update_values(aws_clients)
    assert "pdf_rewrite_failed" not in caplog.text


def test_queue_retry_reuses_upload_after_status_write_failure(
    lambda_handler, aws_clients, gmail_reads
):
    aws_clients.dynamodb.update_item.side_effect = [
        ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}},
            "UpdateItem",
        ),
        {},
    ]
    aws_clients.s3.put_object.side_effect = [
        {},
        ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject"),
    ]

    event = {"Records": [queue_record()]}
    assert lambda_handler(event, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }
    gmail_reads.message.assert_called_once_with("default", "email-id")

    first_upload = aws_clients.s3.put_object.call_args.kwargs
    aws_clients.s3.head_object.return_value = {
        "Metadata": first_upload["Metadata"],
        "ContentType": "application/pdf",
    }
    assert lambda_handler({"Records": [queue_record()]}, None) == {
        "batchItemFailures": []
    }

    assert aws_clients.s3.put_object.call_count == 2
    assert aws_clients.s3.put_object.call_args.kwargs == first_upload
    aws_clients.s3.head_object.assert_called_once_with(
        Bucket=first_upload["Bucket"], Key=first_upload["Key"]
    )
    assert first_upload["IfNoneMatch"] == "*"
    assert first_upload["Key"] == _BANK_PREFIX + "Bank Statement.pdf"
    assert_upload_is_unlocked(first_upload)
    assert {"S": "COMPLETED"} in update_values(aws_clients)
    assert {"BOOL": True} in update_values(aws_clients)


def test_queue_reuses_flat_collision_key_after_failed_status_write(
    lambda_handler, aws_clients, gmail_reads
):
    primary = _BANK_PREFIX + "Bank Statement.pdf"
    objects = {}

    def put_object(**request):
        key = request["Key"]
        assert request["IfNoneMatch"] == "*"
        if key == primary and key not in objects:
            # Another email already used the plain name with identical bytes.
            objects[primary] = {
                "ContentType": request["ContentType"],
                "Metadata": {
                    **request["Metadata"],
                    "attachment-source": "other-source",
                },
            }
        if key in objects:
            raise ClientError(
                {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
            )
        objects[key] = {
            "ContentType": request["ContentType"],
            "Metadata": request["Metadata"],
        }
        return {}

    aws_clients.s3.put_object.side_effect = put_object
    aws_clients.s3.head_object.side_effect = lambda Bucket, Key: objects[Key]
    aws_clients.dynamodb.update_item.side_effect = [
        ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}},
            "UpdateItem",
        ),
        {},
    ]

    event = {"Records": [queue_record()]}
    assert lambda_handler(event, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }
    assert lambda_handler(event, None) == {"batchItemFailures": []}

    requests = [
        call.kwargs for call in aws_clients.s3.put_object.call_args_list
    ]
    source = requests[0]["Metadata"]["attachment-source"]
    fallback = _BANK_PREFIX + f"Bank Statement-{source[:24]}.pdf"
    assert [request["Key"] for request in requests] == [
        primary,
        fallback,
        primary,
        fallback,
    ]
    assert set(objects) == {primary, fallback}
    assert objects[primary]["Metadata"]["attachment-source"] == "other-source"
    assert {
        "L": [
            {
                "M": {
                    "bucket": {"S": requests[1]["Bucket"]},
                    "key": {"S": fallback},
                }
            }
        ]
    } in update_values(aws_clients)


def test_queue_retries_when_s3_cannot_verify_an_existing_upload(
    lambda_handler, aws_clients, gmail_reads, caplog
):
    aws_clients.s3.put_object.side_effect = ClientError(
        {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
    )
    aws_clients.s3.head_object.return_value = {
        "ContentType": "application/pdf",
        "Metadata": None,
        "ETag": "private-existing-etag",
    }
    event = {"Records": [queue_record()]}

    assert lambda_handler(event, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }
    gmail_reads.message.assert_called_once()
    aws_clients.s3.put_object.assert_called_once()
    aws_clients.s3.head_object.assert_called_once()
    aws_clients.dynamodb.update_item.assert_not_called()
    assert '"reason": "s3_existing_object_check_failed"' in caplog.text
    assert "s3_existing_object_check_failed" in caplog.text
    assert "private-existing-etag" not in caplog.text


@pytest.mark.parametrize(
    "entry", [_PASSWORD, [_PASSWORD, "older/path"]], ids=["password", "older"]
)
def test_the_label_table_routes_an_upper_case_pdf(
    lambda_handler, aws_clients, gmail_reads, entry
):
    prefix = "custom/Fixture Cards + Co%"
    aws_clients.ssm.get_parameter.return_value = parameter_response(
        {_LABEL: entry}
    )
    aws_clients.dynamodb.scan.return_value = label_rows(_LABEL, prefix)
    gmail_reads.message.return_value = email_message("Card Statement.PDF")

    assert lambda_handler({"Records": [queue_record()]}, None) == {
        "batchItemFailures": []
    }

    aws_clients.ssm.get_parameter.assert_called_once_with(
        Name="/fixture/statements", WithDecryption=True
    )
    aws_clients.s3.put_object.assert_called_once()
    upload = aws_clients.s3.put_object.call_args.kwargs
    assert upload["Key"] == prefix + "/Card Statement.pdf"
    assert_upload_is_unlocked(upload)


@pytest.mark.parametrize(
    ("path", "settings", "reason"),
    [
        # A path in SSM no longer counts.
        (
            None,
            [_PASSWORD, _BANK_PREFIX],
            "statement_route_not_configured",
        ),
        (_BANK_PREFIX, [_PASSWORD], "invalid_statement_configuration"),
        (
            _BANK_PREFIX,
            [_PASSWORD, _BANK_PREFIX, "extra"],
            "invalid_statement_configuration",
        ),
        (
            "statements/../Fixture/",
            _PASSWORD,
            "invalid_statement_s3_prefix",
        ),
    ],
)
def test_an_invalid_path_or_password_does_not_upload(
    lambda_handler, aws_clients, gmail_reads, path, settings, reason
):
    aws_clients.ssm.get_parameter.return_value = parameter_response(
        {_LABEL: settings}
    )
    aws_clients.dynamodb.scan.return_value = label_rows(_LABEL, path)

    assert lambda_handler({"Records": [queue_record()]}, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }

    gmail_reads.attachment.assert_not_called()
    aws_clients.s3.put_object.assert_not_called()
    assert {"S": "FAILED"} in update_values(aws_clients)
    assert {"S": reason} in update_values(aws_clients)


def test_wrong_pdf_password_can_be_redriven_after_correction(
    lambda_handler, aws_clients, gmail_reads
):
    aws_clients.ssm.get_parameter.return_value = parameter_response(
        {_LABEL: "incorrect-password"}
    )

    assert lambda_handler({"Records": [queue_record()]}, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }

    gmail_reads.attachment.assert_called_once()
    aws_clients.s3.put_object.assert_not_called()
    assert {"S": "FAILED"} in update_values(aws_clients)
    assert {"S": "pdf_password_invalid"} in update_values(aws_clients)
    assert {"BOOL": True} in update_values(aws_clients)

    aws_clients.dynamodb.get_item.return_value["Item"]["extraction_status"] = {
        "S": "FAILED"
    }
    aws_clients.ssm.get_parameter.return_value = parameter_response(
        {_LABEL: _PASSWORD}
    )

    assert lambda_handler(
        {"Records": [queue_record("redriven-task")]}, None
    ) == {"batchItemFailures": []}

    aws_clients.s3.put_object.assert_called_once()
    assert_upload_is_unlocked(aws_clients.s3.put_object.call_args.kwargs)
    assert {"S": "COMPLETED"} in update_values(aws_clients)


def test_second_attachment_terminal_error_records_the_first_upload(
    lambda_handler, aws_clients, gmail_reads, statement_pdf
):
    second = EmailAttachment(
        "second-pdf", "Other statement.pdf", "application/pdf"
    )
    gmail_reads.message.return_value = EmailMessage(
        "email-id", (email_message().attachments[0], second)
    )
    gmail_reads.attachment.side_effect = [
        statement_pdf,
        encrypted_pdf("different-password"),
    ]

    assert lambda_handler({"Records": [queue_record()]}, None) == {
        "batchItemFailures": [{"itemIdentifier": "task-42"}]
    }

    aws_clients.ssm.get_parameter.assert_called_once_with(
        Name="/fixture/statements", WithDecryption=True
    )
    aws_clients.s3.put_object.assert_called_once()
    upload = aws_clients.s3.put_object.call_args.kwargs
    assert upload["Key"] == _BANK_PREFIX + "Bank Statement.pdf"
    aws_clients.dynamodb.update_item.assert_called_once()
    values = update_values(aws_clients)
    assert {"S": "FAILED"} in values
    assert {"S": "pdf_password_invalid"} in values
    assert {
        "L": [
            {
                "M": {
                    "bucket": {"S": upload["Bucket"]},
                    "key": {"S": upload["Key"]},
                }
            }
        ]
    } in values


def test_non_insert_records_never_fetch_registration(
    lambda_handler, aws_clients, gmail_reads
):
    event = {"Records": [stream_record("MODIFY"), stream_record("REMOVE")]}

    assert lambda_handler(event, None) == {"batchItemFailures": []}
    aws_clients.dynamodb.get_item.assert_not_called()
    aws_clients.sqs.send_message.assert_not_called()
    gmail_reads.message.assert_not_called()


def test_stream_dispatch_and_sqs_delivery_export_once(
    lambda_handler, aws_clients, gmail_reads
):
    assert lambda_handler({"Records": [stream_record()]}, None) == {
        "batchItemFailures": []
    }
    aws_clients.dynamodb.get_item.assert_not_called()
    gmail_reads.message.assert_not_called()
    aws_clients.sqs.send_message.assert_called_once()
    queued = aws_clients.sqs.send_message.call_args.kwargs
    assert queued["QueueUrl"] == _QUEUE_URL
    assert json.loads(queued["MessageBody"]) == {
        "event_type": "EMAIL_EXTRACTION",
        "connection_id": "default",
        "message_id": "email-id",
    }

    assert lambda_handler(
        {"Records": [queue_record(body=queued["MessageBody"])]}, None
    ) == {"batchItemFailures": []}
    assert {"S": "COMPLETED"} in update_values(aws_clients)
    assert_upload_is_unlocked(aws_clients.s3.put_object.call_args.kwargs)
    aws_clients.dynamodb.get_item.return_value["Item"]["extraction_status"] = {
        "S": "COMPLETED"
    }

    assert lambda_handler(
        {
            "Records": [
                queue_record("duplicate-task", body=queued["MessageBody"])
            ]
        },
        None,
    ) == {"batchItemFailures": []}
    aws_clients.s3.put_object.assert_called_once()
    gmail_reads.message.assert_called_once()


def test_stream_send_failure_remains_retryable(
    lambda_handler, aws_clients, caplog
):
    aws_clients.sqs.send_message.side_effect = ClientError(
        {
            "Error": {
                "Code": "ServiceUnavailable",
                "Message": "private-sdk-detail",
            }
        },
        "SendMessage",
    )

    assert lambda_handler({"Records": [stream_record()]}, None) == {
        "batchItemFailures": [{"itemIdentifier": "42"}]
    }
    aws_clients.dynamodb.get_item.assert_not_called()
    assert "extraction_task_enqueue_failed" in caplog.text
    assert "private-sdk-detail" not in caplog.text


def test_lambda_discovery_registers_only_pdf_metadata(
    lambda_handler, aws_clients, monkeypatch
):
    monkeypatch.setenv("DYNAMODB_LABELS_TABLE_NAME", "Labels")
    aws_clients.dynamodb.scan.return_value = {
        "Items": [
            {
                "connection_id": {"S": "default"},
                "label_id": {"S": "watched"},
                "Label_Name": {"S": _LABEL},
                "is_pdf": {"BOOL": True},
                "is_email_notif": {"BOOL": False},
                "PdfProcessed": {"BOOL": True},
                "pdf_max_timestamp": {"N": str(_CHECKPOINT)},
            }
        ],
        "Count": 1,
        "ScannedCount": 1,
    }
    aws_clients.dynamodb.put_item.return_value = {}
    client = Mock()
    monkeypatch.setattr(GmailReader, "get_client", Mock(return_value=client))
    gmail_messages = client.users.return_value.messages.return_value
    gmail_messages.list.return_value.execute.side_effect = [
        {"messages": [{"id": "picture"}], "nextPageToken": "next"},
        {"messages": [{"id": "statement"}]},
        {},
    ]

    def metadata(message_id, mime_type, filename, timestamp):
        return {
            "id": message_id,
            "threadId": "thread",
            "historyId": "history",
            "labelIds": ["watched"],
            "internalDate": timestamp,
            "payload": {
                "mimeType": "multipart/mixed",
                "headers": [{"name": "Subject", "value": "fixture"}],
                "parts": [{"mimeType": mime_type, "filename": filename}],
            },
        }

    gmail_messages.get.return_value.execute.side_effect = [
        metadata("picture", "image/png", "scan.png", str(_CHECKPOINT + 2000)),
        metadata(
            "statement",
            "application/octet-stream",
            "statement.PDF",
            str(_CHECKPOINT + 1000),
        ),
    ]

    result = lambda_handler(
        {
            "event_type": "EMAIL_DISCOVERY",
            "label": _LABEL,
            "has_attachment": True,
        },
        None,
    )

    assert result["labels"] == [
        {
            "label_id": "watched",
            "registered": 1,
            "skipped": 1,
            "max_timestamp": _CHECKPOINT + 1000,
        }
    ]
    assert [
        request.kwargs["q"] for request in gmail_messages.list.call_args_list
    ] == [
        f"(after:{_CHECKPOINT // 1000 - 1}) has:attachment",
        f"(after:{_CHECKPOINT // 1000 - 1}) has:attachment",
        f"(after:1 before:{_CHECKPOINT // 1000 + 1}) has:attachment",
    ]
    second_page = gmail_messages.list.call_args_list[1]
    assert second_page.kwargs["pageToken"] == "next"
    assert all(
        "body" not in request.kwargs["fields"]
        for request in gmail_messages.get.call_args_list
    )
    gmail_messages.attachments.assert_not_called()
    aws_clients.dynamodb.put_item.assert_called_once()
    item = aws_clients.dynamodb.put_item.call_args.kwargs["Item"]
    assert item["message_id"] == {"S": "statement"}
    assert item["subject"] == {"S": "fixture"}
    assert item["has_attachment"] == {"BOOL": True}
    assert item["processing_type"] == {"S": "PDF"}
    assert "payload" not in item
    aws_clients.dynamodb.update_item.assert_called_once()


def test_discovery_integrates_gmail_pagination_and_metadata_projection(
    monkeypatch,
):
    monkeypatch.setattr("email_reader.email_discovery.sleep", Mock())
    store = Mock(spec_set=EmailReaderDynamoDBApi)
    store.get_email.return_value = None
    store.insert_email.return_value = True
    store.get_items.return_value = [
        {
            "label_id": "bank",
            "Label_Name": "Bank/ICICI",
            "is_pdf": False,
            "is_email_notif": True,
            "Processed": False,
            "connection_id": "account",
        },
        {
            "label_id": "foreign",
            "Label_Name": "Bank/ICICI",
            "connection_id": "other",
        },
    ]
    client = Mock()
    messages = client.users.return_value.messages.return_value
    messages.list.side_effect = [
        Mock(
            execute=Mock(
                return_value={
                    "messages": [{"id": "m1"}],
                    "nextPageToken": "p2",
                }
            )
        ),
        Mock(execute=Mock(return_value={"messages": [{"id": "m2"}]})),
    ]
    timestamps = {"m1": "3000", "m2": "2000"}
    messages.get.side_effect = lambda **request: Mock(
        execute=Mock(
            return_value={
                "id": request["id"],
                "threadId": "thread",
                "historyId": "100",
                "labelIds": ["bank"],
                "internalDate": timestamps[request["id"]],
                "payload": {
                    "mimeType": "text/html",
                    "body": {"data": "never persist payload bytes"},
                },
            }
        )
    )
    discovery = EmailDiscovery(
        dynamodb=store,
        reader=GmailReader(Mock(get_client=Mock(return_value=client))),
        labels_table="Labels",
        transactions_table="EmailTransactions",
        connection_id="account",
    )

    result = discovery.run({"has_attachment": False})

    assert result["labels"] == [
        {
            "label_id": "bank",
            "registered": 2,
            "skipped": 0,
            "max_timestamp": 3000,
        }
    ]
    list_parameters = {
        "userId": "me",
        "labelIds": ["bank"],
        "maxResults": 500,
        "includeSpamTrash": True,
    }
    assert messages.list.call_args_list == [
        call(**list_parameters),
        call(**list_parameters, pageToken="p2"),
    ]
    # Two reads per message keep a long scan within Gmail's quota.
    assert [
        (read.kwargs["id"], read.kwargs["format"])
        for read in messages.get.call_args_list
    ] == [
        (identifier, projection)
        for identifier in ("m1", "m2")
        for projection in ("metadata", "full")
    ]
    client.users.return_value.labels.assert_not_called()
    assert [
        registration.args[0]
        for registration in store.insert_email.call_args_list
    ] == ["EmailTransactions", "EmailTransactions"]
    assert all(
        "payload" not in registration.args[1]
        for registration in store.insert_email.call_args_list
    )
    store.update_fields.assert_called_once_with(
        "Labels",
        {"connection_id": "account", "label_id": "bank"},
        {"Processed": True, "max_timestamp": 3000},
        conditions={
            "Label_Name": "Bank/ICICI",
            "Processed": False,
            "max_timestamp": None,
        },
    )


_RECEIVED = datetime(2026, 12, 31, 19, 0, tzinfo=timezone.utc)
_INDIA = timezone(timedelta(hours=5, minutes=30))
_CLOCK = datetime(2027, 2, 1, 7, 0, tzinfo=timezone.utc)


class NotificationPipeline:
    """Connect discovery to extraction through in-memory AWS state."""

    def __init__(self, handler, aws, sample, label):
        self.handler, self.aws, self.sample = handler, aws, sample
        self.row = None
        self.objects = {}
        self.extra_parts = []
        # Gmail confirmed the domain of the sender.
        self.verified = sample.sender.rpartition("@")[2].rstrip(">")
        self.label = label
        self.route("fixture/route/")
        aws.dynamodb.put_item.side_effect = self.put_item
        aws.dynamodb.get_item.side_effect = lambda **_: (
            {} if self.row is None else {"Item": self.row}
        )
        aws.dynamodb.update_item.side_effect = self.update_item
        aws.s3.put_object.side_effect = self.put_object
        aws.s3.head_object.side_effect = lambda Bucket, Key: self.objects[Key]
        aws.ssm.get_parameter.side_effect = lambda **_: parameter_response({})

    def route(self, path):
        """Set the path of the watched label."""
        self.aws.dynamodb.scan.return_value = label_rows(
            self.label,
            path,
            is_pdf={"BOOL": False},
            is_email_notif={"BOOL": True},
        )

    def put_item(self, **request):
        if self.row is not None:
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException"}},
                "PutItem",
            )
        self.row = dict(request["Item"])
        return {}

    def update_item(self, **request):
        if request["TableName"] != "EmailTransactions":
            return {}
        names = request["ExpressionAttributeNames"]
        values = request["ExpressionAttributeValues"]
        for alias, name in names.items():
            if alias.startswith("#field"):
                self.row[name] = values[alias.replace("#field", ":value")]
        return {}

    def put_object(self, **request):
        if request["Key"] in self.objects:
            raise ClientError(
                {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
            )
        self.objects[request["Key"]] = request
        return {}

    def gmail_message(self, **request):
        body = {
            "mimeType": self.sample.mime_type,
            "body": {
                "data": base64.urlsafe_b64encode(
                    self.sample.content.encode()
                ).decode()
            },
        }
        payload = {
            "mimeType": "multipart/mixed",
            "headers": [
                {
                    "name": "Authentication-Results",
                    "value": "mx.google.com; spf=pass; dmarc=pass (p=REJECT)"
                    f" header.from={self.verified}",
                },
                {"name": "From", "value": self.sample.sender},
                {"name": "To", "value": "account@example.net"},
                {"name": "Subject", "value": self.sample.subject},
            ],
            "parts": [body, *self.extra_parts],
        }
        return Mock(
            execute=Mock(
                return_value={
                    "id": "email-id",
                    "threadId": "thread-id",
                    "historyId": "1",
                    "labelIds": ["watched"],
                    "internalDate": str(int(_RECEIVED.timestamp() * 1000)),
                    "payload": payload,
                }
            )
        )

    def discover(self):
        return self.handler(
            {"event_type": "EMAIL_DISCOVERY", "has_attachment": False}, None
        )

    def extract(self):
        """Pass the insert through the stream and deliver its SQS task."""
        self.handler({"Records": [stream_record()]}, None)
        body = self.aws.sqs.send_message.call_args.kwargs["MessageBody"]
        return self.handler({"Records": [queue_record(body=body)]}, None)

    @property
    def status(self):
        return self.row["extraction_status"]["S"]


@pytest.fixture
def notification_pipeline(lambda_handler, aws_clients, monkeypatch):
    monkeypatch.setenv("DYNAMODB_LABELS_TABLE_NAME", "Labels")
    clock = Mock(wraps=datetime)
    clock.now.return_value = _CLOCK
    monkeypatch.setattr("email_reader.email_extraction.datetime", clock)
    monkeypatch.setattr("email_reader.email_discovery.sleep", Mock())
    # Fix the runtime timezone, which Lambda reads from TZ.
    monkeypatch.setattr(
        "email_reader.email_discovery._received_times",
        lambda _: tuple(
            _RECEIVED.astimezone(zone).isoformat(timespec="milliseconds")
            for zone in (timezone.utc, _INDIA)
        ),
    )

    def build(label, **changes):
        sample = SAMPLES[label]._replace(**changes)
        pipeline = NotificationPipeline(
            lambda_handler, aws_clients, sample, label
        )
        client = Mock()
        users = client.users.return_value
        users.labels.return_value.list.return_value.execute.return_value = {
            "labels": [{"id": "watched", "name": label}]
        }
        messages = users.messages.return_value
        messages.list.return_value.execute.return_value = {
            "messages": [{"id": "email-id"}]
        }
        pipeline.messages = messages
        messages.get.side_effect = pipeline.gmail_message
        monkeypatch.setattr(
            GmailReader, "get_client", Mock(return_value=client)
        )
        return pipeline

    return build


@pytest.mark.parametrize("label", SAMPLES)
def test_notification_reaches_its_receipt_month_as_version_3(
    notification_pipeline, label, caplog
):
    caplog.set_level(logging.DEBUG, logger="email_reader")
    pipeline = notification_pipeline(label)
    sample = pipeline.sample

    pipeline.discover()
    assert pipeline.row["processing_type"] == {"S": "NOTIFICATION"}
    assert pipeline.row["has_attachment"] == {"BOOL": False}
    assert pipeline.extract() == {"batchItemFailures": []}

    message_key = hashlib.sha256(b'["default","email-id"]').hexdigest()
    key = f"fixture/route/transactions/2027/Jan/{message_key}.json"
    assert list(pipeline.objects) == [key]
    stored = pipeline.objects[key]["Body"].decode()
    assert json.loads(stored) == {
        "schema_version": 3,
        "provider": "gmail",
        "processing_type": "NOTIFICATION",
        "message_id": "email-id",
        "thread_id": "thread-id",
        "selected_label": label,
        "from": sample.sender.rpartition("<")[2].rstrip(">"),
        "to": ["account@example.net"],
        "subject": sample.subject,
        "received_at_utc": "2026-12-31T19:00:00.000+00:00",
        "received_at_local": "2027-01-01T00:30:00.000+05:30",
        "processed_at": "2027-02-01T07:00:00.000+00:00",
        "body": expected_body(sample),
    }
    assert pipeline.status == "COMPLETED"
    for private in (
        sample.fields["description"],
        sample.fields["amount"],
        sample.subject,
        label,
        "email-id",
        "fixture/route",
    ):
        assert private not in caplog.text

    # Another scan and another delivery change nothing.
    pipeline.discover()
    assert pipeline.extract() == {"batchItemFailures": []}
    pipeline.aws.s3.put_object.assert_called_once()


def test_notification_retry_keeps_its_reservation_after_a_route_change(
    notification_pipeline,
):
    pipeline = notification_pipeline("Bank/ICICI/ICICI-CC")
    pipeline.discover()
    pipeline.aws.s3.put_object.side_effect = [
        ClientError({"Error": {"Code": "SlowDown"}}, "PutObject")
    ]
    assert pipeline.extract()["batchItemFailures"]
    assert "extraction_status" not in pipeline.row
    reserved = pipeline.row["mail_export"]

    pipeline.route("another/route/")
    pipeline.aws.s3.put_object.side_effect = pipeline.put_object

    assert pipeline.extract() == {"batchItemFailures": []}
    assert pipeline.row["mail_export"] == reserved
    assert [key.split("/")[1] for key in pipeline.objects] == ["route"]


@pytest.mark.parametrize(
    ("changes", "status", "field", "reason"),
    [
        (
            {"content": "Please update your KYC."},
            "EXCLUDED",
            "exclusion_reason",
            "kyc_notice",
        ),
        (
            {"content": "A new layout with INR 5 debited."},
            "FAILED",
            "extraction_error",
            "unrecognized_notification_layout",
        ),
        (
            {"sender": "alerts@example.com"},
            "FAILED",
            "extraction_error",
            "unsupported_notification_issuer",
        ),
    ],
)
def test_notification_without_a_transaction_writes_no_json(
    notification_pipeline, changes, status, field, reason
):
    pipeline = notification_pipeline("Bank/HDFC/CCExpense", **changes)
    pipeline.discover()

    response = pipeline.extract()

    # Unknown layouts reach the dead-letter queue. Known exclusions do not.
    assert bool(response["batchItemFailures"]) is (status == "FAILED")
    assert pipeline.status == status
    assert pipeline.row[field] == {"S": reason}
    assert "mail_export" not in pipeline.row
    assert pipeline.objects == {}
    if status == "EXCLUDED":
        assert pipeline.extract() == {"batchItemFailures": []}
        assert pipeline.objects == {}


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (None, "statement_route_not_configured"),
        ("a/../b", "invalid_statement_s3_prefix"),
    ],
)
def test_notification_without_a_valid_route_is_saved_as_failed(
    notification_pipeline, path, reason
):
    pipeline = notification_pipeline("Bank/SBI")
    pipeline.route(path)
    pipeline.discover()

    assert pipeline.extract()["batchItemFailures"]
    assert pipeline.row["extraction_error"] == {"S": reason}
    assert "mail_export" not in pipeline.row
    assert pipeline.objects == {}


def test_a_forged_sender_is_saved_as_failed(notification_pipeline):
    """The From header names the bank, but Gmail confirmed another domain."""
    pipeline = notification_pipeline("Bank/SBI")
    pipeline.verified = "example.com"
    pipeline.discover()

    assert pipeline.extract()["batchItemFailures"]
    assert pipeline.row["extraction_error"] == {
        "S": "unverified_notification_sender"
    }
    assert pipeline.objects == {}


def test_notification_with_a_file_is_registered_for_review(
    notification_pipeline,
):
    pipeline = notification_pipeline("Bank/SBI")
    pipeline.extra_parts = [
        {
            "mimeType": "text/calendar",
            "filename": "invite.ics",
            "body": {"attachmentId": "file"},
        }
    ]
    pipeline.discover()
    assert pipeline.row["has_attachment"] == {"BOOL": True}

    assert pipeline.extract()["batchItemFailures"]
    assert pipeline.row["extraction_error"] == {
        "S": "unsupported_notification_attachment"
    }
    assert pipeline.objects == {}


def test_sbi_failed_registration_can_replay_with_html_and_generic_logo(
    notification_pipeline,
):
    label = "Bank/SBI/Transactions"
    sample = SAMPLES[label]
    pipeline = notification_pipeline(label, subject="Remittance advice")
    original = pipeline.gmail_message

    def multipart(**request):
        gmail = original(**request)
        payload = gmail.execute.return_value["payload"]
        html = (
            sample.content.replace(">Sender<", ">By<") + '<img src="cid:logo">'
        )
        payload["parts"] = [
            {
                "mimeType": "multipart/alternative",
                "parts": [
                    {
                        "mimeType": "text/plain",
                        "body": {
                            "data": base64.urlsafe_b64encode(
                                b"Flattened text"
                            ).decode()
                        },
                    },
                    {
                        "mimeType": "text/html",
                        "body": {
                            "data": base64.urlsafe_b64encode(
                                html.encode()
                            ).decode()
                        },
                    },
                ],
            },
            {
                "mimeType": "application/octet-stream",
                "filename": "icon.png",
                "body": {"attachmentId": "unused"},
                "headers": [
                    {"name": "Content-Disposition", "value": "inline"},
                    {"name": "Content-ID", "value": "<logo>"},
                ],
            },
        ]
        return gmail

    pipeline.messages.get.side_effect = multipart
    pipeline.discover()
    assert pipeline.row["has_attachment"] == {"BOOL": False}
    pipeline.row["extraction_status"] = {"S": "FAILED"}
    pipeline.row["has_attachment"] = {"BOOL": True}
    assert pipeline.extract() == {"batchItemFailures": []}
    assert pipeline.status == "COMPLETED"
    assert pipeline.row["has_attachment"] == {"BOOL": False}
    (upload,) = pipeline.objects.values()
    assert json.loads(upload["Body"])["body"] == expected_body(sample)
    pipeline.messages.attachments.assert_not_called()
    assert pipeline.extract() == {"batchItemFailures": []}
    pipeline.aws.s3.put_object.assert_called_once()


def test_beneficiary_confirmation_is_final_without_an_upload(
    notification_pipeline,
):
    pipeline = notification_pipeline(
        "Bank/SBI/Transactions",
        content="NEFT transaction has been credited to beneficiary bank.",
    )
    pipeline.discover()
    assert pipeline.extract() == {"batchItemFailures": []}
    assert pipeline.status == "EXCLUDED"
    assert pipeline.row["exclusion_reason"] == {
        "S": "beneficiary_credit_confirmation"
    }
    assert pipeline.objects == {}


@pytest.mark.parametrize(
    "content,status,code",
    [
        (
            "TDR/STDR No XX0000 for INR 10.00 has been created on 31/12/26.",
            "EXCLUDED",
            "term_deposit_created",
        ),
        (
            "TDS of INR 10.00 deducted for interest paid on A/c No XX0000.",
            "FAILED",
            "missing_notification_date",
        ),
    ],
)
def test_sbi_receipt_or_undated_movement(
    notification_pipeline, content, status, code
):
    pipeline = notification_pipeline("Bank/SBI/Transactions", content=content)
    pipeline.discover()
    response = pipeline.extract()
    assert bool(response["batchItemFailures"]) is (status == "FAILED")
    assert pipeline.status == status
    field = "exclusion_reason" if status == "EXCLUDED" else "extraction_error"
    assert pipeline.row[field] == {"S": code}
    assert "mail_export" not in pipeline.row
    assert pipeline.objects == {}
