"""End-to-end synthetic table export, versioned fetch, claim and atomic write."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from book_keeper.book_keeper import BookKeeper
from book_keeper.database_writer.aurora_writer import (
    AuroraWriter,
    StatementPersistenceError,
    StatementRevisionConflict,
)
from book_keeper.ingestion_models import StatementRevision
from book_keeper.investments.coin import CoinReader
from book_keeper.notification_readers.models import UnsupportedNotificationPath
from book_keeper.statement_readers.exceptions import StatementValidationError
from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.core.models import EmailBodyPart, EmailContent
from email_reader.file_processor.coin import export_table

from tests.book_keeper.fake_database import FakeDatabase

PREFIX = "statements/investments/"
KEY = "a" * 64
REV = StatementRevision("test", PREFIX + "2026/Jan/" + KEY + ".json", "one")
ROW = "<tr><td>Synthetic<br><span>Folio no.: , NAV: ₹1.230000 Stamp Duty: ₹0</span></td><td>₹2.10<br>1.23456789 units</td></tr>"


def envelope(count=1):
    html = (
        "<h1>Allotment success</h1><table><tr><th>Fund</th><th>Amount</th></tr>"
        + ROW * count
        + "</table>"
    )
    content = EmailContent(
        "test" + chr(64) + "qmailer.zerodha.net",
        "",
        "Coin by Zerodha - Allotment report - 02-01-2026",
        "",
        (EmailBodyPart("text/html", html),),
    )
    return dict(
        export_table(content),
        message_key=KEY,
        received_at="2026-01-02T05:31:00+05:30",
        processed_at="2026-01-02T00:01:01Z",
    )


def service(data):
    store = Mock()
    store.read.return_value = SimpleNamespace(
        content=json.dumps(data).encode()
    )
    database = FakeDatabase()
    reader = CoinReader("test", PREFIX, store)
    return (
        BookKeeper(
            AuroraWriter(database.connect()), Mock(), coin_reader=reader
        ),
        database,
        store,
    )


CREDIT_NOTE = (
    "<tr><td colspan='2'><span>Amount will be credited directly to your "
    "bank account.</span></td></tr>"
)


def export(family, rows, sender="qmailer.zerodha.net", heading=None):
    """Export one email in the current layout."""
    heading = heading or family.capitalize() + " success"
    html = f"<h1>{heading}</h1><table><tr><th>Fund</th><th>Amount</th></tr>"
    subject = f"Coin by Zerodha - {family.capitalize()} report - 02-01-2026"
    body = EmailBodyPart("text/html", html + rows + "</table>")
    return export_table(
        EmailContent("test" + chr(64) + sender, "", subject, "", (body,))
    )


def envelope_of(exported):
    return dict(
        exported,
        message_key=KEY,
        received_at="2026-01-02T05:31:00+05:30",
        processed_at="2026-01-02T00:01:01Z",
    )


@pytest.mark.parametrize(
    ("nav", "amount", "units", "expected", "shortened"),
    [
        ("₹10.5000", "₹99.75", "9.5 units", "99.75", 0),
        # Some reports leave out the rupee sign and the word "units".
        ("10.5000", "₹99.75", "9.5", "99.75", 0),
        ("₹10.5000", "₹1.5e+06", "9.5 units", "1500000", 1),
    ],
)
def test_current_redemption_report(nav, amount, units, expected, shortened):
    row = (
        f"<tr><td>Synthetic<br><span>NAV: {nav}</span></td>"
        f"<td>{amount}<br><span>{units}</span></td></tr>"
    )
    exported = export("redemption", row + CREDIT_NOTE)
    assert len(exported["rows"]) == 1
    keeper, db, _ = service(envelope_of(exported))
    assert keeper.process_coin(REV)
    (order,) = db.orders
    assert (order["units"], order["nav"]) == ("9.5", "10.5000")
    assert order["amount"] == expected
    # These are not printed, so they are not stored as zero.
    for name in ("settlement_type", "exit_load", "stt", "folio"):
        assert order[name] is None
    result = keeper.coin_reader.read(REV)
    assert result.metadata["shortened_amounts"] == shortened


def test_allotment_folio_with_a_check_digit():
    row = ROW.replace("Folio no.: ,", "Folio no.: 12345/67,")
    keeper, db, _ = service(envelope_of(export("allotment", row)))
    assert keeper.process_coin(REV)
    assert db.orders[0]["folio"] == "12345/67"


@pytest.mark.parametrize(
    ("family", "rows", "options"),
    [
        # A failed order uses the same table.
        ("allotment", ROW, {"heading": "Allotment failed"}),
        ("redemption", ROW, {"heading": "Allotment success"}),
        ("allotment", ROW, {"sender": "example.invalid"}),
        ("allotment", ROW, {"sender": "mailer.zerodha.com"}),
        # Only the known note can close the redemption table.
        ("allotment", ROW + CREDIT_NOTE, {}),
        ("redemption", CREDIT_NOTE + ROW, {}),
        ("redemption", ROW + CREDIT_NOTE + CREDIT_NOTE, {}),
        ("redemption", CREDIT_NOTE, {}),
        ("redemption", ROW + CREDIT_NOTE.replace("Amount", "Order"), {}),
        ("redemption", ROW + CREDIT_NOTE.replace("'2'", "'3'"), {}),
    ],
)
def test_unknown_coin_layouts_are_refused(family, rows, options):
    with pytest.raises(EmailReaderError, match="unrecognized_coin_layout"):
        export(family, rows, **options)


@pytest.mark.parametrize(
    "title",
    [
        "Coin by Zerodha - Order report - 02-01-2026",
        "Coin by Zerodha - Order update - 02-01-2026",
        "Coin by Zerodha - STP(sell) order(s) triggered - 02-01-2026",
        "Coin by Zerodha - STP(buy) order triggered - 02-01-2026",
        "Coin by Zerodha \u2014 Updates \u2014 02-01-2026",
    ],
)
def test_order_progress_is_excluded_but_unknown_mail_fails(title):
    def parse(subject):
        sender = "test" + chr(64) + "qmailer.zerodha.net"
        return export_table(EmailContent(sender, "", subject, "", ()))

    with pytest.raises(NotificationExcludedError):
        parse(title)
    with pytest.raises(EmailReaderError, match="unrecognized_coin_layout"):
        parse("Coin by Zerodha - New report - 02-01-2026")


def test_two_equal_orders_not_reduced_or_replayed():
    doc = envelope(2)
    keeper, db, store = service(doc)
    assert keeper._process_documents([REV]) == 1
    assert keeper._process_documents([REV]) == 0
    store.read.assert_called_once_with(REV.location, version_id=REV.version_id)
    assert keeper.process_coin(replace(REV, version_id="copy")) is False
    assert db.statuses() == ["COMPLETED", "DUPLICATE"]
    assert [r["source_row_locator"] for r in db.orders] == ["1", "2"]
    for row in db.orders:
        assert row["units"] == "1.23456789" and row["nav"] == "1.230000"
        assert row["transaction_date"] is row["folio"] is None
    assert db.rows == []
    doc["rows"][1][0] = doc["rows"][1][0].replace("1.230000", "1.230001")
    store.read.return_value.content = json.dumps(doc).encode()
    with pytest.raises(StatementRevisionConflict):
        keeper.process_coin(replace(REV, version_id="change"))
    assert db.statuses()[-1] == "FAILED" and len(db.orders) == 2


def test_redemption_has_no_inferred_bank_credit():
    doc = envelope()
    doc.update(
        family="redemption",
        headers=[
            "Fund",
            "Settl. type*",
            "Units",
            "Nav",
            "Amount",
            "Exit Load",
            "STT",
        ],
        rows=[
            [
                "Synthetic",
                "synthetic",
                "1.25",
                "4.50",
                "Rs. 5.60",
                "Rs. 0.01",
                "Rs. 0",
            ]
        ],
    )
    keeper, db, _ = service(doc)
    assert keeper.process_coin(REV)
    assert not db.rows and db.orders[0]["exit_load"] == "0.01"
    assert db.orders[0]["stamp_duty"] is None


@pytest.mark.parametrize(
    "change",
    [
        "header",
        "missing",
        "extra",
        "amount",
        "day",
        "unknown",
        "key",
        "status",
        "empty",
    ],
)
def test_any_bad_row_rejects_entire_table(change):
    doc = envelope(2)
    row = doc["rows"][-1]
    if change == "header":
        doc["headers"] = ["Other", "Amount"]
    if change == "missing":
        row.pop()
    if change == "extra":
        row.append("")
    if change == "amount":
        row[1] = "₹NaN\n1 units"
    if change == "day":
        doc["received_at"] = "2026-02-02T00:01:00Z"
    if change == "unknown":
        doc["raw_body"] = "unexpected"
    if change == "key":
        doc["message_key"] = "b" * 64
    if change == "status":
        row[0] += "\nrejected"
    if change == "empty":
        doc["rows"] = []
    keeper, db, _ = service(doc)
    with pytest.raises(StatementValidationError):
        keeper.process_coin(REV)
    assert not db.orders and db.statuses() == ["FAILED"]


@pytest.mark.parametrize(
    "key",
    [
        "wrong",
        "statements/investments/../invalid",
        "statements/transactions/2026/Jan/" + KEY + ".json",
    ],
)
def test_path_before_claim(key):
    keeper, db, store = service(envelope())
    with pytest.raises(UnsupportedNotificationPath):
        keeper.process_coin(replace(REV, key=key))
    assert not db.statements
    store.read.assert_not_called()


def test_rollback_on_second_batch_and_redelivery():
    keeper, db, _ = service(envelope(101))
    db.fail("insert_orders", on_call=2, response={"numberOfRecordsUpdated": 0})
    with pytest.raises(StatementPersistenceError):
        keeper.process_coin(REV)
    assert db.rollbacks and not db.orders
    assert keeper.process_coin(REV)
    assert len(db.orders) == 101


def test_order_claim_loss_is_atomic():
    keeper, db, _ = service(envelope())
    claim = keeper.database_writer.claim_statement(REV, "INVESTMENT_EMAIL")
    result = keeper.coin_reader.read(REV)
    db.expire_leases()
    with pytest.raises(StatementPersistenceError):
        keeper.database_writer.save_statement(claim, result)
    assert not db.orders
