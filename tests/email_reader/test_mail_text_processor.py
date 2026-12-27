"""Test the transaction document format without Gmail or storage."""

import pytest

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import EmailBodyPart, EmailContent, EmailMessage
from email_reader.file_processor import MailTextProcessor

_PROCESSED_AT = "2026-12-01T01:00:00.000+00:00"


@pytest.mark.parametrize(
    ("parts", "body"),
    [
        (
            (EmailBodyPart("text/plain", "Amount: \u20b942\r\nStatus: paid"),),
            "Amount: \u20b942\r\nStatus: paid",
        ),
        (
            (
                EmailBodyPart(
                    "text/html",
                    "<head><title>Hidden</title></head>"
                    "<table><tr><td>Amount</td><td>&#8377;42</td></tr>"
                    "<tr><td>Status</td><td>paid</td></tr></table>"
                    "<style>Hidden</style><script>Hidden</script>",
                ),
            ),
            "Amount \u20b942\nStatus paid",
        ),
    ],
)
def test_processes_headers_and_readable_body(parts, body):
    mail = EmailMessage(
        "message-key",
        (),
        EmailContent(
            '"Example, Bank" <alerts@example.com>',
            '"One, A" <a@example.net>, b@example.net',
            "Synthetic transaction",
            "2026-11-30T22:30:00.000+00:00",
            parts,
        ),
    )

    assert MailTextProcessor().process(mail, processed_at=_PROCESSED_AT) == {
        "schema_version": 1,
        "message_id": "message-key",
        "from": "alerts@example.com",
        "to": ["a@example.net", "b@example.net"],
        "subject": "Synthetic transaction",
        "received_at": "2026-11-30T22:30:00.000+00:00",
        "processed_at": _PROCESSED_AT,
        "body": body,
    }
    assert body not in repr(mail)


@pytest.mark.parametrize("body", [None, "<img src='cid:logo'>", "  "])
def test_requires_a_readable_body(body):
    content = (
        None
        if body is None
        else EmailContent(
            "", "", "", _PROCESSED_AT, (EmailBodyPart("text/html", body),)
        )
    )

    with pytest.raises(EmailReaderError) as error:
        MailTextProcessor().process(
            EmailMessage("message", (), content), processed_at=_PROCESSED_AT
        )

    assert error.value.code == "message_body_unavailable"


@pytest.mark.parametrize(
    ("parts", "body"),
    [
        (
            [("text/plain", "Amount:  42 \r\n\r\nStatus: paid")],
            "Amount: 42\nStatus: paid",
        ),
        (
            [("text/html", "<td>Amount<td>&#8377;42&nbsp;INR")],
            "Amount\t\u20b942 INR",
        ),
        (
            [("text/plain", "<p>Amount</p><p>42</p>")],
            "Amount\n42",
        ),
        (
            [
                (
                    "text/html",
                    "<!DOCTYPE html><html><head><title>x</title></head><body>"
                    "<img src='cid:logo'><table><tr><th>Amount</th><td></td>"
                    "<td>4\u200b2</td></tr></table><script>x</script></body>",
                )
            ],
            "Amount\t42",
        ),
        (
            [
                ("text/plain", "Paid 42 at Example"),
                ("text/html", "<p>Paid <b>42</b></p><p>at Example</p>"),
            ],
            "Paid 42 at Example",
        ),
        (
            [("text/plain", "Paid 42"), ("text/plain", "Paid 43")],
            "Paid 42\nPaid 43",
        ),
    ],
    ids=["plain", "fragment", "mislabelled", "document", "copies", "distinct"],
)
def test_notification_text_keeps_field_boundaries(parts, body):
    content = EmailContent(
        "",
        "",
        "",
        _PROCESSED_AT,
        tuple(EmailBodyPart(*part) for part in parts),
    )

    assert MailTextProcessor.notification_text(content) == body


def test_notification_text_requires_content():
    content = EmailContent("", "", "", _PROCESSED_AT, ())

    with pytest.raises(EmailReaderError, match="message_body_unavailable"):
        MailTextProcessor.notification_text(content)
