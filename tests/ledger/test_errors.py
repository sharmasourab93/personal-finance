from unittest import TestCase

from botocore.exceptions import (
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
)

from ledger.errors import LedgerError, describe
from ledger.storage.aurora import AuroraStartupError


def aws(code, message="private-marker"):
    return ClientError(
        {"Error": {"Code": code, "Message": message}}, "Example"
    )


def database(state):
    return aws("DatabaseErrorException", f"private-marker; SQLState: {state}")


class ErrorTests(TestCase):
    def test_every_kind_of_error_has_a_fixed_code(self):
        for error, code, can_retry in (
            (LedgerError("source_rows_missing"), "source_rows_missing", False),
            (
                AuroraStartupError("aurora_probe_unavailable"),
                "aurora_probe_unavailable",
                True,
            ),
            (
                AuroraStartupError("aurora_connection_missing_fields"),
                "aurora_connection_missing_fields",
                False,
            ),
            (NoCredentialsError(), "access_denied", False),
            (aws("AccessDeniedException"), "access_denied", False),
            (aws("DatabaseResumingException"), "database_unavailable", True),
            (aws("ThrottlingException"), "database_unavailable", True),
            (aws("StatementTimeoutException"), "database_timeout", True),
            (aws("BadRequestException"), "database_request_failed", False),
            (
                ReadTimeoutError(endpoint_url="private-marker"),
                "database_timeout",
                True,
            ),
            (
                EndpointConnectionError(endpoint_url="private-marker"),
                "database_unavailable",
                True,
            ),
            (database("40P01"), "database_busy", True),
            (database("42501"), "access_denied", False),
            (database("28P01"), "login_failed", False),
            (database("23514"), "database_rule_broken", False),
            (database("42P01"), "database_error_42p01", False),
            (MemoryError(), "out_of_memory", False),
            (KeyError("private-marker"), "unexpected_error", False),
        ):
            with self.subTest(code=code, error=type(error).__name__):
                failure = describe(error)
                self.assertEqual(
                    (failure.code, failure.can_retry), (code, can_retry)
                )
                self.assertRegex(failure.code, "^[a-z0-9_]+$")
