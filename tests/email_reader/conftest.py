"""Shared fixtures for the email reader tests."""

from pathlib import Path

import pytest

_GMAIL = (
    Path(__file__).resolve().parents[2] / "personal_finance/email_reader/gmail"
)

# These command modules are kept out of Git, so a fresh clone cannot test them.
if not all((_GMAIL / name).is_file() for name in ("authorize.py", "local.py")):
    collect_ignore = ["test_gmail_cli.py"]


@pytest.fixture
def stream_arn():
    return (
        "arn:aws:dynamodb:us-east-1:123456789012:table/test/stream/2026-01-01"
    )


@pytest.fixture
def stream_record(stream_arn):
    def make(
        event_name="INSERT", message_id="synthetic-message", sequence="100"
    ):
        return {
            "eventSource": "aws:dynamodb",
            "eventSourceARN": stream_arn,
            "eventName": event_name,
            "dynamodb": {
                "Keys": {
                    "connection_id": {"S": "synthetic-connection"},
                    "message_id": {"S": message_id},
                },
                "SequenceNumber": sequence,
            },
        }

    return make
