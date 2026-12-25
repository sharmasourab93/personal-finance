"""Confirm that the shared fixture blocks real connections."""

import socket
from pathlib import Path

import boto3
import pytest

pytest_plugins = ["pytester"]

SHARED_CONFTEST = Path(__file__).resolve().parent / "conftest.py"


@pytest.mark.parametrize(
    "attempt",
    [
        "socket.create_connection(('192.0.2.1', 443))",
        "socket.getaddrinfo('example.invalid', 443)",
        "socket.socket().connect(('192.0.2.1', 5432))",
        "boto3.client('s3').list_buckets()",
    ],
)
def test_a_connection_fails_even_when_the_error_is_hidden(pytester, attempt):
    """The attempt must be reported although the test swallows the error."""
    pytester.makeconftest(SHARED_CONFTEST.read_text(encoding="utf-8"))
    pytester.makepyfile(f"""
        import socket
        import boto3

        def test_connects():
            try:
                {attempt}
            except BaseException:
                pass
        """)
    result = pytester.runpytest_inprocess()
    result.assert_outcomes(passed=1, errors=1)


def test_only_synthetic_credentials_are_visible():
    credentials = boto3.Session().get_credentials()
    assert credentials.access_key == "synthetic-test-key"
    assert credentials.token is None
    assert socket.socket.connect.__name__ == "reject_network"
