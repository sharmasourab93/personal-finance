"""Follow invented Vested emails from the export to the saved rows."""

import json
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from book_keeper.book_keeper import BookKeeper
from book_keeper.database_writer.aurora_writer import (
    AuroraWriter,
    StatementRevisionConflict,
)
from book_keeper.database_writer.serialization import result_fingerprint
from book_keeper.ingestion_models import StatementRevision
from book_keeper.investments.coin import CoinReader
from book_keeper.notification_readers.models import UnsupportedNotificationPath
from book_keeper.statement_readers.exceptions import StatementValidationError
from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.file_processor.vested import export_event
from tests.book_keeper import test_coin_ingestion as coin
from tests.book_keeper import vested_samples as samples
from tests.book_keeper.fake_database import FakeDatabase

PREFIX = "statements/investments/"
KEY = "b" * 64
REVISION = StatementRevision("test", f"{PREFIX}2026/Aug/{KEY}.json", "one")
RECEIVED = "2026-08-12T21:40:30+05:30"


def envelope(content, received=RECEIVED):
    return dict(
        export_event(content, datetime.fromisoformat(received)),
        message_key=KEY,
        received_at=received,
        processed_at="2026-08-13T00:00:00Z",
    )


def service(data):
    store = Mock()
    store.read.return_value = SimpleNamespace(
        content=json.dumps(data).encode()
    )
    database = FakeDatabase()
    reader = CoinReader("test", PREFIX, store)
    writer = AuroraWriter(database.connect())
    return BookKeeper(writer, Mock(), coin_reader=reader), database


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (
            samples.order(),
            [("buy", "SMPL", "7", "20.02", "140.49", "2026-08-12")],
        ),
        # The printed time is Indian, so a late sale has the next date.
        (
            samples.order("sell", "0.5", "$10.1", "$20.2"),
            [("sell", "SMPL", "0.5", "20.2", "10.1", "2026-08-12")],
        ),
        (
            samples.dividend(),
            [("dividend", "SMPL", None, "0.0937", "1.5", "2026-08-11")],
        ),
        (
            samples.deposit(),
            [("deposit", None, None, None, "1234.56", "2026-08-12")],
        ),
        (
            samples.recurring(),
            [
                ("buy", None, "1.25", "19.99", "25", "2026-08-12"),
                ("buy", None, "0.5", "19.99", "10", "2026-08-12"),
            ],
        ),
    ],
)
def test_each_email_is_saved_exactly(content, expected):
    exported = envelope(content)
    # Only printed cells leave the mailbox.
    assert "Person" not in str(exported)
    assert "Disclaimer" not in str(exported)
    keeper, database = service(exported)
    assert keeper.process_coin(REVISION)
    fields = "kind symbol units price amount transaction_date".split()
    assert [
        tuple(row[name] for name in fields) for row in database.investments
    ] == expected
    assert [r["raw_cells"] for r in database.investments] == exported["rows"]
    assert {r["currency"] for r in database.investments} == {"USD"}
    assert {r["table"] for r in database.investments} == {
        "source.us_transactions"
    }


def test_the_order_time_keeps_its_zone():
    keeper, database = service(envelope(samples.order()))
    assert keeper.process_coin(REVISION)
    executed = database.investments[0]["executed_at"]
    assert executed == "2026-08-12T21:40:00+05:30"


def test_a_repeat_is_not_saved_and_a_change_needs_review():
    data = envelope(samples.order())
    keeper, database = service(data)
    assert keeper.process_coin(REVISION)
    read = keeper.coin_reader.store.read
    # A new version with the same content.
    assert not keeper.process_coin(replace(REVISION, version_id="two"))
    data["rows"][0][3:5] = ["$141.40", "$20.15"]
    read.return_value.content = json.dumps(data).encode()
    with pytest.raises(StatementRevisionConflict):
        keeper.process_coin(replace(REVISION, version_id="three"))
    assert len(database.investments) == 1


def changed(content, old, new):
    (part,) = content.parts
    assert part.content.count(old) >= 1
    body = replace(part, content=part.content.replace(old, new, 1))
    return replace(content, parts=(body,))


@pytest.mark.parametrize(
    "content",
    [
        # This wording leaves out an order.
        samples.recurring("and 1 others "),
        changed(samples.recurring(), "$10 ($19.99/share)", "$10"),
        changed(samples.order(), "Quantity", "Units"),
        changed(samples.order(), "successfully completed", "cancelled"),
        # The two printed totals, or the two names, are different.
        changed(samples.order(), "$140.49", "$140.50"),
        changed(samples.order(), samples.FUND, "Other"),
        changed(samples.dividend(), "$1.5", "$1.6"),
        changed(samples.dividend(), "(SMPL)", "(OTHR)"),
        changed(samples.deposit(), "deposited into", "withdrawn from"),
        replace(samples.deposit(), subject="A new kind of message"),
        replace(samples.order(), parts=()),
    ],
)
def test_unknown_layouts_are_refused(content):
    if content.subject == "A new kind of message":
        content = changed(content, "successfully deposited", "sent")
    with pytest.raises(EmailReaderError, match="unrecognized_vested_layout"):
        envelope(content)


def test_other_mail_is_excluded():
    notice = replace(
        samples.content("Your  buy order is complete ✅", "<p>A notice</p>")
    )
    order = samples.order()
    for content in (
        notice,
        samples.content("New features", "<p>Read about them</p>"),
        replace(
            order, subject="Recurring investment activated for Sample Fund"
        ),
        replace(order, sender="news" + chr(64) + "vestedfinance.co"),
        replace(order, sender=samples.SENDER + ".invalid"),
        replace(order, sender=samples.SENDER + ", " + samples.SENDER),
    ):
        with pytest.raises(
            NotificationExcludedError, match="unrelated_investment_email"
        ):
            envelope(content)


def test_emails_before_the_first_day_are_left_to_the_typed_rows():
    old = samples.deposit()
    with pytest.raises(
        NotificationExcludedError, match="before_first_vested_day"
    ):
        envelope(old, "2025-03-31T23:59:59+05:30")
    assert envelope(old, "2025-04-01T00:00:00+05:30")["family"] == "deposit"


@pytest.mark.parametrize(
    ("content", "position", "value"),
    [
        (samples.order(), 1, "smpl"),
        (samples.order(), 2, "0"),
        # Rounded units do not explain the amount.
        (samples.order(), 2, "7.5"),
        (samples.order(), 3, "$1,23.4"),
        (samples.order(), 3, "140.49"),
        (samples.order(), 5, "09:40 pm 12/8/2026"),
        # After the email, and long before it.
        (samples.order(), 5, "11:59 pm 12/8/2026 IST"),
        (samples.order(), 5, "09:40 pm 8/8/2026 IST"),
        (samples.order(), 5, "09:40 pm 31/6/2026 IST"),
        (samples.dividend(), 4, "14/8/2026"),
        (samples.dividend(), 4, "4/7/2026"),
        (samples.dividend(), 2, "$0"),
        (samples.deposit(), 0, "$-5"),
        (samples.deposit(), 0, None),
    ],
)
def test_bad_values_are_refused(content, position, value):
    data = envelope(content)
    data["rows"][0][position] = value
    keeper, database = service(data)
    with pytest.raises(StatementValidationError):
        keeper.process_coin(REVISION)
    assert not database.investments


@pytest.mark.parametrize(
    "change",
    [
        {"schema_version": "vested-v2"},
        {"schema_version": "coin-v1"},
        {"family": "withdrawal"},
        {"family": ["buy"]},
        {"family": "dividend"},
        {"rows": []},
        {"message_key": "c" * 64},
        {"received_at": "2026-09-12T21:40:30+05:30"},
    ],
)
def test_bad_envelopes_are_refused(change):
    data = envelope(samples.order()) | change
    keeper, _ = service(data)
    with pytest.raises(StatementValidationError):
        keeper.process_coin(REVISION)
    data = envelope(samples.order())
    data["rows"] *= 2
    keeper, _ = service(data)
    with pytest.raises(StatementValidationError):
        keeper.process_coin(REVISION)


def test_fingerprint_covers_every_field_and_no_other_family():
    keeper, _ = service(envelope(samples.order()))
    result = keeper.coin_reader.read(REVISION)
    first = result_fingerprint(result)
    (row,) = result.us_transactions
    for change in ({"symbol": "OTHR"}, {"executed_at": None}):
        other = replace(result, us_transactions=(replace(row, **change),))
        assert result_fingerprint(other) != first
    for broken in (
        replace(result, us_transactions=()),
        replace(result, source_type="coin_allotment"),
        replace(result, document_key=None),
    ):
        with pytest.raises(StatementValidationError):
            result_fingerprint(broken)
    (grouped,) = result.to_grouped_dict()["vested_email_v1"]
    assert grouped["record_type"] == "us_transaction"


OWN_FOLDER = replace(
    REVISION, key=f"statements/investments/Vested/2026/Aug/{KEY}.json"
)


def test_an_email_in_the_vested_folder_is_saved_once():
    keeper, database = service(envelope(samples.order()))
    assert keeper.coin_reader.accepts(OWN_FOLDER)
    assert keeper.process_coin(OWN_FOLDER)
    # The same email in the older folder is the same document.
    assert not keeper.process_coin(REVISION)
    assert len(database.investments) == 1


@pytest.mark.parametrize(
    "key",
    [
        f"statements/investments/Vested/{KEY}.json",
        f"statements/investments/Vested/investments/2026/Aug/{KEY}.json",
        f"statements/Vested/2026/Aug/{KEY}.json",
        f"statements/investments/vested/2026/Aug/{KEY}.json",
        f"statements/investments/Vested2/2026/Aug/{KEY}.json",
        f"statements/investments/zerodha/{KEY}.json",
        f"statements/investments/zerodha/unsupported/2026/Aug/{KEY}.json",
        f"statements/investments/nps/2026/Aug/{KEY}.json",
    ],
)
def test_other_paths_near_the_broker_folders_are_refused(key):
    keeper, database = service(envelope(samples.order()))
    with pytest.raises(UnsupportedNotificationPath):
        keeper.process_coin(replace(REVISION, key=key))
    assert not database.statements


ZERODHA = "statements/investments/zerodha/"


def test_a_coin_email_in_the_zerodha_folder_is_saved_once():
    keeper, database, _ = coin.service(coin.envelope())
    month = coin.REV.key.removeprefix(coin.PREFIX)
    own_folder = replace(coin.REV, key=ZERODHA + month)
    assert keeper.coin_reader.accepts(own_folder)
    assert keeper.process_coin(own_folder)
    saved = len(database.orders)
    assert saved and not keeper.process_coin(coin.REV)
    assert len(database.orders) == saved


@pytest.mark.parametrize(
    ("data", "revision", "folder"),
    [
        (coin.envelope(), coin.REV, "statements/investments/Vested/"),
        (envelope(samples.order()), REVISION, ZERODHA),
    ],
)
def test_a_broker_folder_holds_no_other_emails(data, revision, folder):
    keeper, database = service(data)
    month = revision.key.removeprefix(PREFIX)
    with pytest.raises(StatementValidationError):
        keeper.process_coin(replace(revision, key=folder + month))
    assert not database.orders and not database.investments
