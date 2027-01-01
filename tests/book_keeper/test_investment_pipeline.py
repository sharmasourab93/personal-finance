"""Follow synthetic investment emails from Gmail to the database writes.

Real code runs at every step between the mailbox and the SQL. Only Gmail,
SSM, S3, DynamoDB and Aurora are replaced.
"""

import json
import re
from io import BytesIO
from unittest.mock import Mock

import pytest
from pypdf import PdfReader, PdfWriter

from book_keeper.book_keeper import BookKeeper, MessageProcessingError
from book_keeper.database_writer.aurora_writer import AuroraWriter
from book_keeper.ingestion_models import MessageReceipt, StatementRevision
from book_keeper.notifications import is_archived
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.storage.s3_document_store import (
    S3DocumentStore,
)
from email_reader.core.attachment_selection import PDF_RULES, AttachmentRule
from email_reader.core.models import (
    EmailAttachment,
    EmailMessage,
    ExtractionRegistration,
)
from email_reader.core.secrets import ReferencedStatementSettingsProvider
from email_reader.dynamodb.label_settings import LabelSettingsProvider
from email_reader.email_extraction import (
    EmailExtraction,
    PdfAttachmentExporter,
)
from email_reader.file_processor import PdfProcessor
from tests.book_keeper.fake_database import FakeDatabase
from tests.book_keeper.investment_samples import (
    cas_pages,
    change,
    note_pages,
    render_pdf,
)
from tests.book_keeper.pension_samples import pension_pages
from tests.book_keeper.samples import document

_LABEL = "Synthetic/Investments"
_PASSWORD = "synthetic-password"
_ACTIVE = "root/statements/investments/"
_ARCHIVE = _ACTIVE + "unsupported/"


def locked(content):
    """Encrypt a statement as the provider does."""
    writer = PdfWriter(clone_from=PdfReader(BytesIO(content)))
    writer.encrypt(_PASSWORD, algorithm="AES-128")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


NOTE = locked(render_pdf(note_pages()))
PENSION = locked(render_pdf(pension_pages()))
CAS = locked(render_pdf(cas_pages(commission=True), True))


class Pipeline:
    def __init__(self, monkeypatch):
        monkeypatch.setitem(
            PDF_RULES,
            _LABEL,
            tuple(
                AttachmentRule(
                    "example.invalid",
                    re.compile("synthetic"),
                    re.compile(name),
                    action,
                )
                for name, action in (
                    (r"note.*\.pdf", "PROCESS"),
                    (r"cas.*\.pdf", "PROCESS"),
                    (r"[0-9]+_[A-Za-z]+[0-9]+\.pdf", "PROCESS"),
                    (r"terms\.pdf", "EXCLUDE"),
                )
            ),
        )
        self.objects = {}
        self.database = FakeDatabase()
        service = build_default_service()
        monkeypatch.setattr(S3DocumentStore, "read", self._read)
        self.keeper = BookKeeper(
            AuroraWriter(self.database.connect()), service
        )

    def _read(self, location, *, version_id=None):
        key = location.split("/", 3)[3]
        return StatementInput(location, self.objects[key])

    def _put(self, content, destination, *, source_id):
        assert not PdfReader(BytesIO(content)).is_encrypted
        assert destination["key"] not in self.objects
        self.objects[destination["key"]] = content

    def receive(self, files, message_id="message"):
        """Run the Email Reader for one message."""
        repository = Mock()
        repository.load.return_value = ExtractionRegistration(
            "gmail",
            _LABEL,
            None,
            processing_type="PDF",
            sender="reports" + chr(64) + "example.invalid",
            subject="synthetic",
        )
        reader = Mock()
        reader.read_message.return_value = EmailMessage(
            message_id,
            tuple(
                EmailAttachment(name, name, "application/pdf")
                for name in files
            ),
        )
        reader.read_attachment.side_effect = lambda _c, _m, part: files[
            part.filename
        ]
        secrets = Mock()
        secrets.resolve.return_value = {_LABEL: _PASSWORD}
        labels = Mock()
        labels.get_items.return_value = [
            {
                "connection_id": "default",
                "Label_Name": _LABEL,
                "s3_path": _ACTIVE,
            }
        ]
        extraction = EmailExtraction(
            repository=repository,
            readers=Mock(resolve=Mock(return_value=reader)),
            statement_settings=LabelSettingsProvider(
                labels,
                table_name="labels",
                passwords=ReferencedStatementSettingsProvider(secrets),
            ),
            exporter=PdfAttachmentExporter(
                pdf=PdfProcessor(),
                storage=Mock(put_pdf=Mock(side_effect=self._put)),
                bucket="synthetic-bucket",
            ),
            mail_exporter=Mock(),
            connection={
                "connection_id": "default",
                "password_reference": {"parameter": "synthetic"},
            },
        )
        return extraction.run("default", message_id)

    def notify(self, key, message_id):
        """Deliver the S3 event for one stored object."""
        return self.keeper.process_message(
            MessageReceipt("queue", message_id, 1),
            json.dumps({"Records": [document(key)]}),
        )

    def tables(self):
        names = [
            row["table"].split(".")[-1] for row in self.database.investments
        ]
        return {name: names.count(name) for name in set(names)}


@pytest.fixture
def pipeline(monkeypatch):
    return Pipeline(monkeypatch)


def test_locked_attachments_become_rows_exactly_once(pipeline):
    files = {
        "note-1.pdf": NOTE,
        "cas-1.pdf": CAS,
        "terms.pdf": NOTE,
        "unknown.pdf": NOTE,
    }
    result = pipeline.receive(files)
    assert result.error_code is None
    assert [o["action"] for o in result.attachment_outcomes] == [
        "PROCESS",
        "PROCESS",
        "EXCLUDE",
        "ARCHIVE",
    ]
    assert set(pipeline.objects) == {
        _ACTIVE + "note-1.pdf",
        _ACTIVE + "cas-1.pdf",
        _ARCHIVE + "unknown.pdf",
    }
    expected = {
        "trade_source_tracker": 4,
        "charge_source_tracker": 8,
        "asset_source_tracker": 10,
    }
    assert pipeline.notify(_ACTIVE + "note-1.pdf", "one") == 1
    assert pipeline.notify(_ACTIVE + "cas-1.pdf", "two") == 1
    assert pipeline.tables() == expected

    # The same event again, then the same files from another email.
    assert pipeline.notify(_ACTIVE + "note-1.pdf", "three") == 0
    pipeline.receive({"note-2.pdf": NOTE, "cas-2.pdf": CAS}, "other")
    assert pipeline.notify(_ACTIVE + "note-2.pdf", "four") == 0
    assert pipeline.notify(_ACTIVE + "cas-2.pdf", "five") == 0
    assert pipeline.tables() == expected


def test_a_locked_pension_statement_becomes_rows_once(pipeline):
    name = "1_Jan2026.pdf"
    assert pipeline.receive({name: PENSION}).error_code is None
    assert set(pipeline.objects) == {_ACTIVE + name}
    assert pipeline.notify(_ACTIVE + name, "one") == 1
    assert pipeline.tables() == {"pension_source_tracker": 10}
    pipeline.receive({"2_Jan2026.pdf": PENSION}, "other")
    assert pipeline.notify(_ACTIVE + "2_Jan2026.pdf", "two") == 0
    assert pipeline.tables() == {"pension_source_tracker": 10}


def test_an_archived_file_is_acknowledged_without_being_read(
    pipeline, monkeypatch
):
    pipeline.receive({"unknown.pdf": NOTE, "note-1.pdf": NOTE})
    key = _ARCHIVE + "unknown.pdf"
    assert key in pipeline.objects
    read = Mock(side_effect=AssertionError("archived file was opened"))
    with monkeypatch.context() as patch:
        patch.setattr(S3DocumentStore, "read", read)
        assert pipeline.notify(key, "one") == 0
    read.assert_not_called()
    assert pipeline.tables() == {}

    # A file beside it in the same event is still processed.
    records = [document(key), document(_ACTIVE + "note-1.pdf")]
    body = json.dumps({"Records": records})
    receipt = MessageReceipt("queue", "two", 1)
    assert pipeline.keeper.process_message(receipt, body) == 1


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("root/statements/investments/zerodha/unsupported/a.pdf", True),
        ("root/statements/investments/zerodha/a.pdf", False),
        ("root/statements/investments/unsupported.pdf", False),
        ("root/statements/bank/unsupported/a.pdf", False),
    ],
)
def test_only_the_investment_archive_is_skipped(key, expected):
    assert is_archived(StatementRevision("bucket", key, "1")) is expected


def test_a_correction_is_held_and_the_first_version_stays(pipeline):
    fixed = render_pdf(change(cas_pages(), "PAYOUT-CR", "CORRECTED"), True)
    pipeline.receive({"cas-1.pdf": CAS, "cas-2.pdf": locked(fixed)})
    pipeline.notify(_ACTIVE + "cas-1.pdf", "one")
    with pytest.raises(MessageProcessingError) as caught:
        pipeline.notify(_ACTIVE + "cas-2.pdf", "two")
    assert caught.value.code == "statement_revision_conflict"
    assert caught.value.status == "FAILED"
    assert pipeline.tables() == {"asset_source_tracker": 10}


def test_one_bad_attachment_does_not_stop_the_others(pipeline):
    result = pipeline.receive({"note-1.pdf": b"not a pdf", "cas-1.pdf": CAS})
    assert result.status == "FAILED"
    assert [o["action"] for o in result.attachment_outcomes] == [
        "FAILED",
        "PROCESS",
    ]
    assert pipeline.notify(_ACTIVE + "cas-1.pdf", "one") == 1


def test_an_unknown_layout_fails_without_saving_rows(pipeline):
    pages = change(note_pages(), "Order no.", "New heading")
    pipeline.receive({"note-1.pdf": locked(render_pdf(pages))})
    with pytest.raises(MessageProcessingError) as caught:
        pipeline.notify(_ACTIVE + "note-1.pdf", "one")
    assert caught.value.code == "statement_validation_failed"
    assert caught.value.status == "FAILED"
    assert pipeline.tables() == {}
