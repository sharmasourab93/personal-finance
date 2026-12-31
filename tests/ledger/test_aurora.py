"""The Data API client of the ledger, without AWS."""

import json
import os
from unittest import TestCase
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, ReadTimeoutError

from ledger.storage import aurora

_CONNECTION = {
    "region": "example",
    "cluster_arn": "cluster",
    "database_name": "database",
    "secret_arn": "private-marker",
}
_AWAKE = {"records": [[{"longValue": 1}]]}
_TIMEOUT = ReadTimeoutError(endpoint_url="private-marker")


def aws(code):
    return ClientError(
        {"Error": {"Code": code, "Message": "private-marker"}}, "Example"
    )


class AuroraTests(TestCase):
    def setUp(self):
        self.now = 0.0
        self.api, self.probe = Mock(), Mock()
        self.api.begin_transaction.return_value = {"transactionId": "tx"}
        self.enterContext(patch.object(aurora, "monotonic", lambda: self.now))
        self.sleep = self.enterContext(
            patch.object(aurora, "sleep", side_effect=self.advance)
        )
        self.factory = self.enterContext(
            patch.object(
                aurora.boto3, "client", side_effect=[self.api, self.probe]
            )
        )
        self.client = self.create(json.dumps(_CONNECTION))

    def advance(self, seconds):
        self.now += seconds

    @staticmethod
    def create(value):
        with patch.dict(os.environ, AURORA_CONNECTION=value):
            return aurora.AuroraClient()

    def test_no_client_repeats_a_request_by_itself(self):
        configs = [c.kwargs["config"] for c in self.factory.call_args_list]
        for config in configs:
            self.assertEqual(config.retries["total_max_attempts"], 1)
        self.assertGreater(configs[0].read_timeout, configs[1].read_timeout)

    def test_a_wrong_connection_is_refused(self):
        for value, code in (
            ("private-marker", "aurora_connection_invalid_json"),
            ("[]", "aurora_connection_missing_fields"),
            (
                json.dumps(_CONNECTION | {"secret_arn": " "}),
                "aurora_connection_missing_fields",
            ),
        ):
            with (
                self.subTest(value),
                self.assertRaisesRegex(aurora.AuroraStartupError, f"^{code}$"),
            ):
                self.create(value)

    def test_every_attempt_is_logged_without_private_values(self):
        self.probe.execute_statement.side_effect = [
            _TIMEOUT,
            aws("DatabaseResumingException"),
            _AWAKE,
        ]
        with self.assertLogs(aurora.logger, "DEBUG") as logs:
            self.client.wait_until_ready(timeout_seconds=60)
        reasons = [json.loads(r.getMessage())["reason"] for r in logs.records]
        self.assertEqual(
            reasons,
            ["ReadTimeoutError", "DatabaseResumingException", "awake"],
        )
        self.assertNotIn("private-marker", str(logs.output))
        self.assertFalse(self.api.method_calls)

    def test_waiting_ends_within_its_limit(self):
        def slow(**request):
            self.advance(4)
            raise _TIMEOUT

        self.probe.execute_statement.side_effect = slow
        with (
            self.assertLogs(aurora.logger, "WARNING"),
            self.assertRaisesRegex(
                aurora.AuroraStartupError, "aurora_probe_unavailable"
            ),
        ):
            self.client.wait_until_ready(timeout_seconds=60)
        self.assertLessEqual(self.now, 60)

    def test_a_refused_login_is_not_repeated(self):
        self.probe.execute_statement.side_effect = aws(
            "DatabaseErrorException"
        )
        with self.assertRaises(ClientError):
            self.client.wait_until_ready(timeout_seconds=60)
        self.sleep.assert_not_called()

    def test_a_wrong_answer_is_refused(self):
        self.probe.execute_statement.return_value = {"records": []}
        with self.assertRaisesRegex(
            aurora.AuroraStartupError, "aurora_probe_invalid_result"
        ):
            self.client.wait_until_ready(timeout_seconds=60)

    def test_a_write_that_timed_out_is_never_repeated(self):
        self.api.execute_statement.side_effect = _TIMEOUT
        with self.assertRaises(ReadTimeoutError):
            self.client.execute_statement("INSERT")
        self.api.execute_statement.assert_called_once()

    def test_a_commit_that_timed_out_is_never_repeated(self):
        self.api.commit_transaction.side_effect = _TIMEOUT
        with self.assertRaises(ReadTimeoutError), self.client.transaction():
            pass
        self.api.begin_transaction.assert_called_once()
        self.api.commit_transaction.assert_called_once()

    def test_a_transaction_is_saved_or_undone(self):
        with self.client.transaction() as transaction_id:
            self.client.execute_statement(
                "UPDATE", transaction_id=transaction_id
            )
        request = self.api.execute_statement.call_args.kwargs
        self.assertEqual(request["transactionId"], "tx")
        self.api.commit_transaction.assert_called_once_with(
            resourceArn="cluster",
            secretArn="private-marker",
            transactionId="tx",
        )
        self.api.rollback_transaction.assert_not_called()

        self.api.commit_transaction.reset_mock()
        with self.assertRaises(ValueError), self.client.transaction():
            raise ValueError
        self.api.commit_transaction.assert_not_called()
        self.api.rollback_transaction.assert_called_once()

    def test_a_request_waits_while_the_database_wakes_up(self):
        resuming = aws("DatabaseResumingException")
        self.api.execute_statement.side_effect = [resuming, _AWAKE]
        with self.assertLogs(aurora.logger, "WARNING"):
            self.assertEqual(self.client.execute_statement("SELECT"), _AWAKE)

        self.api.execute_statement.reset_mock()
        self.api.execute_statement.side_effect = resuming
        with (
            self.assertLogs(aurora.logger, "WARNING"),
            self.assertRaises(ClientError),
        ):
            self.client.execute_statement("SELECT")
        self.assertEqual(self.api.execute_statement.call_count, 6)
