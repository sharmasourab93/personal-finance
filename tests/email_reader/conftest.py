"""Shared fixtures for the offline email reader tests."""

import os
import socket
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Fail the test if an SDK attempts to contact a real network service."""
    attempts = []

    def reject_network(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Email reader unit tests must mock network I/O")

    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "synthetic-test-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "synthetic-test-secret")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    for name in ("getaddrinfo", "create_connection"):
        monkeypatch.setattr(socket, name, reject_network)
    # Patching the methods on the existing class also protects imported SDKs.
    with (
        patch.object(socket.socket, "connect", reject_network),
        patch.object(socket.socket, "connect_ex", reject_network),
    ):
        yield
    assert not attempts, "A test attempted to use the network"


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
