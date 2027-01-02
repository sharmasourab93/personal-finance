"""Check email alerts from the S3 event to the saved row, using fakes."""

import json
from copy import deepcopy
from datetime import date, datetime, time, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote_plus

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from aws_mocks import aws_client
from book_keeper.book_keeper import (
    BookKeeper,
    MessageProcessingError,
    failure_code,
)
from book_keeper.database_writer.aurora_writer import (
    AuroraWriter,
    StatementBusyError,
    StatementPersistenceError,
)
from book_keeper.database_writer.notification_writer import (
    NotificationOutcomeUnknown,
    NotificationWriter,
)
from book_keeper.ingestion_models import MessageReceipt, StatementRevision
from book_keeper.notification_readers import (
    InvalidNotificationPayload,
    NotificationReader,
    UnsupportedNotificationPath,
    UnsupportedNotificationSchema,
)
from book_keeper.statement_readers.readers.credit_cards import (
    FederalCreditCardReader,
)
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)
from email_reader.core.models import (
    EmailBodyPart,
    EmailContent,
    EmailMessage,
    ExtractionRegistration,
)
from email_reader.email_extraction import MailTextExporter
from email_reader.file_processor import MailTextProcessor
from tests.book_keeper.fake_database import FakeDatabase
from tests.book_keeper.samples import SCAPIA, context_for, document
from tests.email_reader.notification_samples import SAMPLES, expected_body

_BUCKET = "synthetic-bucket"
_PREFIX = "synthetic/statements/"
_KEY = "a" * 64
_PATH = f"{_PREFIX}bank/transactions/2027/Jan/{_KEY}.json"


def alert(**body):
    """An alert received in January for a transaction made in December."""
    return {
        "schema_version": 3,
        "provider": "gmail",
        "processing_type": "NOTIFICATION",
        "message_id": "00message",
        "thread_id": "00thread",
        "selected_label": "Bank/ICICI/ICICI-CC",
        "from": "alerts@example.com",
        "to": ["user@example.com"],
        "subject": "Synthetic alert",
        "received_at_utc": "2026-12-31T19:00:00.000+00:00",
        "received_at_local": "2027-01-01T00:30:00.000+05:30",
        "processed_at": "2027-02-01T07:00:00.000+00:00",
        "body": {
            "transaction_date": "2026-12-31",
            "posted_date": None,
            "description": "SAMPLE STORE",
            "direction": "debit",
            "amount": "1250.00",
            "currency": "INR",
            "reward_points": None,
            "source_comments": "UPI",
            "institution_code": "icici_credit_card",
            "statement_type": "credit_card",
            "account_reference": "XX0012",
            "reference_number": "000123",
            "running_balance": None,
            "value_date": None,
            "transaction_time": None,
            "source_page_number": None,
        }
        | body,
    }


class Pipeline:
    """BookKeeper with a fake database and in-memory S3 versions."""

    def __init__(self):
        self.database = FakeDatabase()
        client = self.database.connect()
        self.writer = AuroraWriter(client)
        self.notification_writer = NotificationWriter(client)
        self.statements = Mock(spec=StatementExtractionService)
        self.statements.extract_statement.return_value = (
            FederalCreditCardReader().read(context_for(SCAPIA))
        )
        self.objects = {}
        self.s3 = aws_client("s3")
        self.s3.get_object.side_effect = lambda **request: {
            "Body": BytesIO(self.objects[request["Key"], request["VersionId"]])
        }
        self.keeper = BookKeeper(
            self.writer,
            self.statements,
            NotificationReader(_BUCKET, _PREFIX),
            self.notification_writer,
        )
        self.deliveries = 0

    def put(self, content, key=_PATH, version="v1"):
        if not isinstance(content, bytes):
            content = json.dumps(content).encode()
        self.objects[key, version] = content
        return document(quote_plus(key), version)

    def deliver(self, *records, message_id=None):
        self.deliveries += 1
        return self.keeper.process_message(
            MessageReceipt("queue", message_id or str(self.deliveries), 1),
            json.dumps({"Records": list(records)}),
        )

    def rejects(self, *records, **options):
        with pytest.raises(MessageProcessingError) as raised:
            self.deliver(*records, **options)
        return raised.value.code, raised.value.status


@pytest.fixture
def pipeline():
    pipeline = Pipeline()
    with patch("boto3.client", return_value=pipeline.s3):
        yield pipeline


def read(content, key=_PATH):
    store = Mock()
    store.read.return_value.content = (
        content if isinstance(content, bytes) else json.dumps(content).encode()
    )
    reader = NotificationReader(_BUCKET, _PREFIX, store=store)
    return reader.read(StatementRevision(_BUCKET, key, "v1"))


# Contract


@pytest.mark.parametrize("label", SAMPLES)
def test_reads_what_email_reader_writes_for_every_label(label):
    sample = SAMPLES[label]
    content = EmailContent(
        sample.sender,
        "user@example.com",
        sample.subject,
        "",
        (EmailBodyPart(sample.mime_type, sample.content),),
        verified_domains=(sample.sender.rpartition("@")[2].rstrip(">"),),
    )
    stored = {}
    storage = Mock()
    storage.put_metadata.side_effect = lambda document, destination: (
        stored.update(document=document, key=destination["key"])
    )
    exporter = MailTextExporter(
        processor=MailTextProcessor(), storage=storage, bucket=_BUCKET
    )
    registration = ExtractionRegistration(
        "gmail",
        label,
        None,
        processing_type="NOTIFICATION",
        thread_id="thread",
        received_at_utc="2026-12-31T19:00:00.000+00:00",
        received_at_local="2027-01-01T00:30:00.000+05:30",
    )
    message = EmailMessage("message", (), content=content)
    composed, received = exporter.compose_notification(registration, message)
    export = exporter.prepare(
        {"connection_id": "connection", "message_id": "message"},
        f"{_PREFIX}bank",
        datetime(2027, 2, 1, tzinfo=timezone.utc),
        month=received,
    )
    exporter.store(composed, export)

    saved = read(stored["document"], stored["key"])

    assert "/transactions/2027/Jan/" in stored["key"]
    assert saved.message_key == Path(stored["key"]).stem
    assert saved.selected_label == label
    for name, value in expected_body(sample).items():
        actual = getattr(saved, name)
        if isinstance(actual, Decimal):
            assert actual == Decimal(value)
        elif isinstance(actual, time):
            assert actual == time.fromisoformat(value)
        elif isinstance(actual, date):
            assert actual.isoformat() == value
        else:
            assert actual == value


def test_values_are_exact_and_missing_values_stay_missing():
    saved = read(
        alert(
            amount="123456789012345678.120",
            running_balance="-5.10",
            reward_points=12,
            transaction_time="09:15:30",
        )
    )

    assert str(saved.amount) == "123456789012345678.120"
    assert str(saved.running_balance) == "-5.10"
    assert saved.reference_number == "000123"
    assert saved.transaction_time == time(9, 15, 30)
    assert saved.received_at == datetime(2026, 12, 31, 19, tzinfo=timezone.utc)
    assert saved.posted_date is saved.value_date is None
    assert read(alert(amount="0.00")).amount == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"amount": 1250.0},
        {"amount": 1250},
        {"amount": "-1"},
        {"amount": "1,250.00"},
        {"amount": "NaN"},
        {"amount": "1e3"},
        {"amount": None},
        {"amount": "\u0661"},
        {"running_balance": "Infinity"},
        {"running_balance": 5},
        {"currency": "inr"},
        {"currency": "INR\n"},
        {"direction": "unknown"},
        {"description": "  "},
        {"description": "bad\u0000text"},
        {"description": "bad\ud800text"},
        {"source_comments": ""},
        {"reference_number": 123},
        {"account_reference": ""},
        {"reward_points": True},
        {"reward_points": 1.0},
        {"reward_points": 2**63},
        {"transaction_date": None},
        {"transaction_date": "2026-02-30"},
        {"transaction_date": "20261231"},
        {"posted_date": "31-12-2026"},
        {"transaction_time": "9:15"},
        {"transaction_time": "25:00"},
        {"transaction_time": "09:15+05:30"},
        {"source_page_number": 1},
        {"institution_code": "unknown_bank"},
        {"institution_code": ["icici_credit_card"]},
        {"statement_type": "bank_account"},
        {"extra": None},
    ],
)
def test_invalid_body_values_are_rejected(changes):
    with pytest.raises(InvalidNotificationPayload):
        read(alert(**changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"received_at_utc": "2026-12-31T19:00:00"},
        {"received_at_utc": "2026-12-31T18:59:59+00:00"},
        {"received_at_local": "yesterday"},
        {"processed_at": None},
        {"message_id": ""},
        {"thread_id": 5},
        {"selected_label": " "},
        {"body": []},
        {"body": "text"},
        {"extra": 1},
    ],
)
def test_invalid_envelopes_are_rejected(changes):
    with pytest.raises(InvalidNotificationPayload):
        read(alert() | changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": 1},
        {"schema_version": 2},
        {"schema_version": 4},
        {"schema_version": "3"},
        {"schema_version": 3.0},
        {"provider": "other"},
        {"processing_type": "PDF"},
    ],
)
def test_other_schemas_are_rejected(changes):
    with pytest.raises(UnsupportedNotificationSchema):
        read(alert() | changes)


@pytest.mark.parametrize("name", alert()["body"])
def test_every_body_key_must_be_present(name):
    content = alert()
    del content["body"][name]
    with pytest.raises(InvalidNotificationPayload):
        read(content)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html></html>",
        b"[]",
        b"\xff",
        b"\xef\xbb\xbf{}",
        json.dumps(alert()).encode().replace(b'"INR"', b'"INR","amount":"1"'),
        json.dumps([alert(), alert()]).encode(),
        b"[" * 100_000,
    ],
)
def test_malformed_json_is_rejected(content):
    with pytest.raises(InvalidNotificationPayload):
        read(content)


@pytest.mark.parametrize(
    "folder", ["2027/Feb", "2026/Dec", "2026/Jan", "2028/Jan"]
)
def test_folder_must_match_the_local_receipt_month(folder):
    with pytest.raises(InvalidNotificationPayload):
        read(alert(), _PATH.replace("2027/Jan", folder))


@pytest.mark.parametrize(
    ("bucket", "key"),
    [
        ("other-bucket", _PATH),
        (_BUCKET, _PATH.replace(_PREFIX, "other/")),
        (_BUCKET, _PATH.replace("bank/", "bank//")),
        (_BUCKET, _PATH.replace("bank/", "../")),
        (_BUCKET, _PATH.replace("Jan", "01")),
        (_BUCKET, _PATH.replace("Jan", "jan")),
        (_BUCKET, _PATH.replace("/transactions/", "/other/")),
        (_BUCKET, _PATH.replace(_KEY, "A" * 64)),
        (_BUCKET, _PATH.replace(_KEY, "a" * 63)),
        (_BUCKET, _PATH + ".json"),
        (_BUCKET, _PATH.replace(".json", ".txt")),
        (_BUCKET, _PATH + "\n"),
    ],
)
def test_only_approved_paths_are_read(bucket, key):
    store = Mock()
    reader = NotificationReader(_BUCKET, _PREFIX, store=store)
    with pytest.raises(UnsupportedNotificationPath):
        reader.read(StatementRevision(bucket, key, "v1"))
    store.read.assert_not_called()


@pytest.mark.parametrize(
    ("bucket", "prefix"), [("", _PREFIX), (_BUCKET, ""), (_BUCKET, "synth")]
)
def test_missing_configuration_rejects_every_path(bucket, prefix):
    with pytest.raises(UnsupportedNotificationPath):
        NotificationReader(bucket, prefix, store=Mock()).check_path(
            StatementRevision(bucket, _PATH, "v1")
        )


# Routing and saving


def test_alert_is_saved_apart_from_statement_rows(pipeline, caplog):
    record = pipeline.put(alert())
    with caplog.at_level("INFO", logger="book_keeper"):
        assert pipeline.deliver(record) == 0

    pipeline.s3.get_object.assert_called_once_with(
        Bucket=_BUCKET, Key=_PATH, VersionId="v1"
    )
    pipeline.statements.extract_statement.assert_not_called()
    (saved,) = pipeline.database.notifications.values()
    assert saved["amount"] == "1250.00"
    assert saved["source_comments"] == "UPI"
    assert saved["verification_status"] == "PROVISIONAL"
    assert saved["document_id"] == "statement-1"
    (revision,) = pipeline.database.statements.values()
    assert revision["document_type"] == "NOTIFICATION"
    assert revision["status"] == "COMPLETED"
    assert pipeline.database.rows == []
    assert pipeline.database.calls["prepare_statement"] == 0
    assert pipeline.database.messages["1"]["status"] == "COMPLETED"
    assert '"committed_notifications": 1' in caplog.text
    assert "SAMPLE STORE" not in caplog.text


def test_mixed_delivery_keeps_good_documents_and_reports_the_bad_one(
    pipeline, caplog
):
    bad_key = _PATH.replace(_KEY, "b" * 64)
    records = [
        pipeline.put(alert(amount="private"), bad_key),
        document("statement.pdf"),
        pipeline.put(alert()),
    ]
    assert pipeline.rejects(*records) == (
        "invalid_notification_payload",
        "FAILED",
    )
    assert pipeline.database.statuses() == ["FAILED", "COMPLETED", "COMPLETED"]
    types = [
        item["document_type"] for item in pipeline.database.statements.values()
    ]
    assert types == ["NOTIFICATION", "STATEMENT", "NOTIFICATION"]
    assert len(pipeline.database.rows) == 2
    assert list(pipeline.database.notifications) == [_KEY]
    pipeline.statements.extract_statement.assert_called_once()
    assert "notification_failed" in caplog.text
    assert "private" not in caplog.text

    # A redelivery repeats only the failed alert.
    assert pipeline.rejects(*records)[0] == "invalid_notification_payload"
    pipeline.statements.extract_statement.assert_called_once()
    assert len(pipeline.database.notifications) == 1


@pytest.mark.parametrize(
    "key", ["other/file.json", "file.txt", _PATH.replace("Jan", "January")]
)
def test_unsupported_files_are_neither_claimed_nor_read(pipeline, key):
    assert pipeline.rejects(document(key)) == (
        "unsupported_notification_path",
        "FAILED",
    )
    pipeline.s3.get_object.assert_not_called()
    pipeline.statements.extract_statement.assert_not_called()
    assert pipeline.database.statements == {}


def test_unreadable_object_is_retryable_and_missing_object_is_not(pipeline):
    record = pipeline.put(alert())
    load = pipeline.s3.get_object.side_effect
    for code, expected in (
        ("SlowDown", ("document_read_failed", "RETRYABLE_FAILED")),
        ("NoSuchVersion", ("s3_object_not_found", "FAILED")),
    ):
        pipeline.s3.get_object.side_effect = ClientError(
            {"Error": {"Code": code}}, "GetObject"
        )
        assert pipeline.rejects(record) == expected
    pipeline.s3.get_object.side_effect = load
    pipeline.deliver(record)
    assert pipeline.database.statuses() == ["COMPLETED"]


# Repeated deliveries


def test_repeated_delivery_saves_nothing_more(pipeline):
    record = pipeline.put(alert())
    pipeline.deliver(record, message_id="first")
    saved = deepcopy(pipeline.database.notifications)

    for message_id in ("first", "second"):
        pipeline.deliver(record, message_id=message_id)

    assert pipeline.database.notifications == saved
    assert pipeline.database.statuses() == ["COMPLETED"]
    pipeline.s3.get_object.assert_called_once()


def test_copies_are_linked_and_keep_a_later_match(pipeline):
    pipeline.deliver(pipeline.put(alert()))
    (saved,) = pipeline.database.notifications.values()
    saved["verification_status"] = "MATCHED"

    # Only the processing time and number formatting differ.
    copy = alert(amount="1250.0") | {"processed_at": "2027-03-01T00:00:00Z"}
    moved = _PATH.replace("bank/", "")
    pipeline.deliver(
        pipeline.put(copy, version="v2"), pipeline.put(copy, moved)
    )

    assert pipeline.database.statuses() == [
        "COMPLETED",
        "DUPLICATE",
        "DUPLICATE",
    ]
    for item in list(pipeline.database.statements.values())[1:]:
        assert item["duplicate_of"] == "statement-1"
    (after,) = pipeline.database.notifications.values()
    assert after["verification_status"] == "MATCHED"
    assert after["amount"] == "1250.00"


@pytest.mark.parametrize(
    "changed",
    [
        alert(amount="1250.01"),
        alert(source_comments=None),
        alert(value_date="2026-12-31"),
        alert() | {"message_id": "other"},
        alert() | {"selected_label": "Bank/ICICI"},
    ],
)
def test_changed_content_is_flagged_and_never_replaces(pipeline, changed):
    pipeline.deliver(pipeline.put(alert()))
    saved = deepcopy(pipeline.database.notifications)

    record = pipeline.put(changed, version="v2")
    assert pipeline.rejects(record) == ("notification_conflict", "FAILED")

    assert pipeline.database.notifications == saved
    assert pipeline.database.statuses() == ["COMPLETED", "FAILED"]
    second = pipeline.database.statements["statement-2"]
    assert second["error_code"] == "notification_conflict"


def test_equal_payments_in_different_emails_are_both_kept(pipeline):
    other = _PATH.replace(_KEY, "b" * 64)
    pipeline.deliver(pipeline.put(alert()), pipeline.put(alert(), other))

    assert len(pipeline.database.notifications) == 2
    assert pipeline.database.statuses() == ["COMPLETED", "COMPLETED"]


# Claims and uncertain writes


def test_a_live_claim_blocks_other_workers_and_types(pipeline):
    revision = StatementRevision(_BUCKET, _PATH, "v1")
    pipeline.put(alert())
    pipeline.writer.claim_statement(revision, "NOTIFICATION")
    with pytest.raises(StatementBusyError):
        pipeline.keeper.process_notification(revision)

    pipeline.database.expire_leases()
    with pytest.raises(StatementBusyError):
        pipeline.writer.claim_statement(revision)
    assert pipeline.keeper.process_notification(revision) is True


def test_lost_claim_saves_nothing(pipeline):
    revision = StatementRevision(_BUCKET, _PATH, "v1")
    notification = read(alert())
    claim = pipeline.writer.claim_statement(revision, "NOTIFICATION")
    for operation, response in (
        ("lock_notification", {"records": []}),
        ("compare_notification", None),
        ("finish_notification", {"numberOfRecordsUpdated": 0}),
    ):
        if response is None:
            pipeline.database.fail(
                "insert_notification", response={"records": []}
            )
        else:
            pipeline.database.fail(operation, response=response)
        with pytest.raises(StatementPersistenceError):
            pipeline.notification_writer.save_notification(claim, notification)
        assert pipeline.database.notifications == {}
    assert pipeline.database.commits == 0

    statement = pipeline.writer.claim_statement(
        StatementRevision(_BUCKET, "statement.pdf", "v1")
    )
    with pytest.raises(StatementPersistenceError):
        pipeline.notification_writer.save_notification(statement, notification)


@pytest.mark.parametrize("committed", [True, False])
def test_uncertain_commit_is_settled_by_the_next_delivery(pipeline, committed):
    record = pipeline.put(alert())
    database = pipeline.database
    commit = database.commit_transaction

    def time_out(**request):
        if committed:
            commit(**request)
        raise ReadTimeoutError(endpoint_url="offline")

    def roll_back(**request):
        if not committed:
            FakeDatabase.rollback_transaction(database, **request)

    with (
        patch.object(database, "commit_transaction", time_out),
        patch.object(database, "rollback_transaction", roll_back),
    ):
        assert pipeline.rejects(record) == (
            "persistence_not_confirmed",
            "RETRYABLE_FAILED",
        )
    assert database.calls["insert_notification"] == 1
    assert database.calls["fail_statement"] == 0
    assert len(database.notifications) == committed

    database.expire_leases()
    pipeline.deliver(record)
    assert len(database.notifications) == 1
    assert database.statuses() == ["COMPLETED"]


def test_rejected_write_is_recorded_without_provider_details(pipeline):
    error = ClientError(
        {"Error": {"Code": "DatabaseErrorException", "Message": "private"}},
        "ExecuteStatement",
    )
    pipeline.database.fail("insert_notification", error=error)
    assert pipeline.rejects(pipeline.put(alert())) == (
        "aurora_statement_failed",
        "RETRYABLE_FAILED",
    )
    (revision,) = pipeline.database.statements.values()
    assert revision["error_code"] == "aurora_statement_failed"
    assert failure_code(NotificationOutcomeUnknown()) == (
        "persistence_not_confirmed"
    )


# Deployment settings


def test_template_and_handler_agree_on_the_approved_location():
    root = Path(__file__).resolve().parents[2]
    template = (root / "infra/cfn/book-keeper-lambda.yml").read_text("utf-8")
    handler = (
        root / "personal_finance/book_keeper/lambda_handler.py"
    ).read_text("utf-8")
    environment = template.partition("Variables:")[2].partition("VpcConfig")[0]
    assert "-attachment-bucket-name" in environment
    assert "INPUT_OBJECT_PREFIX: !Ref InputObjectPrefix" in environment
    for name in ("INPUT_BUCKET", "INPUT_OBJECT_PREFIX"):
        assert f"{name}:" in environment
        assert f'os.environ.get("{name}"' in handler


def test_bucket_announces_statements_and_alerts():
    root = Path(__file__).resolve().parents[2]
    template = (root / "infra/cfn/s3.yml").read_text("utf-8")
    rules = template.partition("TopicConfigurations:")[2].partition(
        "AWS::NoValue"
    )[0]
    values = [
        line.split("Value: ")[1]
        for line in rules.splitlines()
        if "Value: " in line
    ]
    prefix = "pfin-sourab/statements/"
    salary = "pfin-sourab/salary/"
    assert values == [prefix, ".pdf", salary, ".pdf", prefix, ".json"]


def test_salary_slips_reach_the_reader():
    """The bucket, the queue, the permission and the upload must agree."""
    from book_keeper.upload_salary import PREFIX

    folder = Path(__file__).resolve().parents[2] / "infra/cfn"
    for name in ("s3.yml", "sqs.yml", "book-keeper-lambda.yml"):
        assert PREFIX in (folder / name).read_text("utf-8")
