"""Exercise adapter composition with synthetic Google and AWS transports."""

import base64
import importlib.util
import json
import logging
from datetime import datetime, timezone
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

_STREAM_ARN = "arn:aws:dynamodb:ap-south-1:123456789012:table/EmailTransactions/stream/fixture"
_QUEUE_ARN = "arn:aws:sqs:ap-south-1:123456789012:fixture-extraction"
_QUEUE_URL = (
    "https://sqs.ap-south-1.amazonaws.com/123456789012/fixture-extraction"
)
_LABEL = "Bank/Example/Statements"
_BANK_PREFIX = "fixture/statements/bank/Example/"
_PASSWORD = "fixture-password"
_SETTINGS = {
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
        {_LABEL: [_PASSWORD, _BANK_PREFIX]}
    )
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
    aws_clients.ssm.get_parameter.return_value = parameter_response(
        {_LABEL: {"s3_prefix": "different-prefix"}}
    )

    assert lambda_handler(event, None) == {"batchItemFailures": []}

    transaction_mail.now.assert_called_once_with(timezone.utc)
    aws_clients.ssm.get_parameter.assert_called_once()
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
    assert (
        "record_index=1 reason=s3_existing_object_check_failed" in caplog.text
    )
    assert "s3_existing_object_check_failed" in caplog.text
    assert "private-existing-etag" not in caplog.text


def test_structured_statement_settings_route_an_upper_case_pdf(
    lambda_handler, aws_clients, gmail_reads
):
    prefix = "custom/Fixture Cards + Co%"
    aws_clients.ssm.get_parameter.return_value = parameter_response(
        {_LABEL: {"password": _PASSWORD, "s3_prefix": prefix}}
    )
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
    ("label", "settings", "reason"),
    [
        ("Legacy/Password/Only", _PASSWORD, "statement_route_not_configured"),
        (_LABEL, [_PASSWORD], "invalid_statement_configuration"),
        (_LABEL, [_PASSWORD, " "], "invalid_statement_configuration"),
        (
            _LABEL,
            [_PASSWORD, _BANK_PREFIX, "extra"],
            "invalid_statement_configuration",
        ),
        (
            _LABEL,
            {"password": _PASSWORD, "s3_prefix": "statements/../Fixture/"},
            "invalid_statement_s3_prefix",
        ),
    ],
)
def test_invalid_or_legacy_statement_settings_do_not_upload(
    lambda_handler, aws_clients, gmail_reads, label, settings, reason
):
    aws_clients.dynamodb.get_item.return_value["Item"]["selected_label"] = {
        "S": label
    }
    aws_clients.ssm.get_parameter.return_value = parameter_response(
        {label: settings}
    )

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
        {_LABEL: {"password": "incorrect-password", "s3_prefix": _BANK_PREFIX}}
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
        {_LABEL: {"password": _PASSWORD, "s3_prefix": _BANK_PREFIX}}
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
                "PdfProcessed": {"BOOL": True},
                "pdf_max_timestamp": {"N": "2000"},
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
        metadata("picture", "image/png", "scan.png", "4000"),
        metadata(
            "statement", "application/octet-stream", "statement.PDF", "3000"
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
            "max_timestamp": 3000,
        }
    ]
    assert [
        request.kwargs["q"] for request in gmail_messages.list.call_args_list
    ] == [
        "(after:1) has:attachment",
        "(after:1) has:attachment",
    ]
    assert gmail_messages.list.call_args.kwargs["pageToken"] == "next"
    assert all(
        "body" not in request.kwargs["fields"]
        for request in gmail_messages.get.call_args_list
    )
    gmail_messages.attachments.assert_not_called()
    aws_clients.dynamodb.put_item.assert_called_once()
    item = aws_clients.dynamodb.put_item.call_args.kwargs["Item"]
    assert item["message_id"] == {"S": "statement"}
    assert item["subject"] == {"S": "fixture"}
    assert item["has_attachment"] == {"BOOL": False}
    assert "payload" not in item
    aws_clients.dynamodb.update_item.assert_called_once()


def test_discovery_integrates_gmail_pagination_and_metadata_projection():
    store = Mock(spec_set=EmailReaderDynamoDBApi)
    store.insert_email.return_value = True
    store.get_items.return_value = [
        {
            "label_id": "bank",
            "Label_Name": "Bank",
            "Processed": False,
            "connection_id": "account",
        },
        {
            "label_id": "foreign",
            "Label_Name": "Bank",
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
    messages.get.side_effect = [
        Mock(
            execute=Mock(
                return_value={
                    "id": identifier,
                    "threadId": "thread",
                    "historyId": "100",
                    "labelIds": ["bank"],
                    "internalDate": timestamp,
                    "payload": {
                        "body": {"data": "never persist payload bytes"}
                    },
                }
            )
        )
        for identifier, timestamp in (("m1", "3000"), ("m2", "2000"))
    ]
    discovery = EmailDiscovery(
        dynamodb=store,
        reader=GmailReader(Mock(get_client=Mock(return_value=client))),
        labels_table="Labels",
        transactions_table="EmailTransactions",
        connection_id="account",
    )

    result = discovery.run({})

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
    assert [read.kwargs["format"] for read in messages.get.call_args_list] == [
        "metadata",
        "metadata",
    ]
    assert [read.kwargs["id"] for read in messages.get.call_args_list] == [
        "m1",
        "m2",
    ]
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
            "Label_Name": "Bank",
            "Processed": False,
            "max_timestamp": None,
        },
    )
