"""Exercise a fresh Lambda initialization without contacting AWS."""

import json
import os
import runpy
import traceback
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, ReadTimeoutError

from aws_mocks import aws_client
from book_keeper.database_writer import aurora_client

_ENTRY = (
    Path(__file__).resolve().parents[2]
    / "personal_finance/book_keeper/lambda_handler.py"
)
_CONFIG = json.dumps(
    dict(
        region="ap-south-1",
        cluster_arn="cluster",
        secret_arn="private-marker",
        database_name="test",
    )
)
_RESULT = {"records": [[{"longValue": 1}]]}


def aws_error(code, status=400):
    return ClientError(
        {
            "Error": {"Code": code, "Message": "private-marker"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "StartupRead",
    )


class AuroraStartupTests(TestCase):
    def setUp(self):
        self.ssm = aws_client("ssm")
        self.api = aws_client("rds-data")
        self.probe = aws_client("rds-data")
        self.ssm.get_parameter.return_value = {
            "Parameter": {"Type": "SecureString", "Value": _CONFIG}
        }
        self.probe.execute_statement.return_value = _RESULT
        self.elapsed = 0.0
        self.enterContext(
            patch.object(aurora_client, "monotonic", lambda: self.elapsed)
        )
        self.enterContext(
            patch.object(aurora_client, "uniform", lambda low, high: high)
        )
        self.sleep = self.enterContext(
            patch.object(aurora_client, "sleep", side_effect=self.advance)
        )

    def advance(self, seconds):
        self.elapsed += seconds
        self.assertLessEqual(self.elapsed, 120)

    def start(self, value="/private-marker"):
        clients = [self.api, self.probe]
        if value.startswith("/"):
            clients.insert(0, self.ssm)
        with (
            patch.dict(os.environ, {"AURORA_CONNECTION": value}),
            patch("boto3.client", side_effect=clients) as factory,
        ):
            self.factory = factory
            module = runpy.run_path(
                str(_ENTRY), run_name="book_keeper._startup"
            )
            factory.assert_not_called()
            # The first message connects. Return the live names of the module.
            entry = module["handler"].__globals__
            entry["_start"]()
            return entry

    def test_the_lambda_uses_its_own_login(self):
        """The connection is shared, and names another login."""
        for own, expected in (("own-login", "own-login"), ("", "shared")):
            connection = json.dumps(
                json.loads(_CONFIG) | {"secret_arn": "shared"}
            )
            with (
                self.subTest(own=own),
                patch.dict(
                    os.environ,
                    {
                        "AURORA_CONNECTION": connection,
                        "AURORA_SECRET_ARN": own,
                    },
                ),
                patch("boto3.client", side_effect=[self.api, self.probe]),
            ):
                client = aurora_client.AuroraClient()
                self.assertEqual(client._request["secretArn"], expected)

    def assert_startup_error(self, code, value="/private-marker"):
        with self.assertRaises(RuntimeError) as caught:
            self.start(value)
        self.assertEqual(
            str(caught.exception), f"Aurora startup failed: {code}"
        )
        self.assertNotIn(
            "private-marker",
            "".join(traceback.format_exception(caught.exception)),
        )

    def test_deferred_read_uses_separate_client_without_replaying_writes(self):
        self.ssm.get_parameter.side_effect = [
            aws_error("ThrottlingException"),
            self.ssm.get_parameter.return_value,
        ]
        self.probe.execute_statement.side_effect = [
            ReadTimeoutError(endpoint_url="private-marker"),
            _RESULT,
        ]
        with self.assertLogs(aurora_client.logger, level="WARNING") as logs:
            entry = self.start()
            self.probe.execute_statement.assert_not_called()
            self.assertEqual(
                entry["handler"]({}, None), {"aurora_connected": True}
            )
        self.assertIn("ReadTimeoutError", logs.output[0])
        self.assertNotIn("private-marker", str(logs.output))
        self.assertEqual(
            [call.args[0] for call in self.sleep.call_args_list], [0.2, 1]
        )
        self.assertEqual(self.ssm.get_parameter.call_count, 2)
        self.assertEqual(self.probe.execute_statement.call_count, 2)
        ssm, api, probe = self.factory.call_args_list
        for cold_read in (ssm, probe):
            config = cold_read.kwargs["config"]
            self.assertEqual(config.retries["total_max_attempts"], 1)
        self.assertEqual(ssm.kwargs["config"].read_timeout, 1)
        self.assertGreater(probe.kwargs["config"].read_timeout, 1)
        self.assertGreater(
            api.kwargs["config"].read_timeout,
            probe.kwargs["config"].read_timeout,
        )
        self.assertEqual(api.kwargs["config"].retries["total_max_attempts"], 1)
        client = entry["AURORA_CLIENT"]
        self.assertIs(entry["BOOK_KEEPER"].database_writer.client, client)
        self.api.execute_statement.side_effect = ReadTimeoutError(
            endpoint_url="private-marker"
        )
        with self.assertRaises(ReadTimeoutError):
            client.execute_statement("INSERT INTO example DEFAULT VALUES")
        self.api.execute_statement.assert_called_once()

    def test_unavailable_database_exhausts_budget_before_any_sqs_work(self):
        self.probe.execute_statement.side_effect = aws_error(
            "private-marker", 503
        )
        with self.assertLogs(aurora_client.logger, level="WARNING") as logs:
            entry = self.start(_CONFIG)
            self.sleep.assert_not_called()
            with (
                patch.object(
                    entry["BOOK_KEEPER"], "process_message"
                ) as process,
                self.assertRaisesRegex(
                    entry["StatementIngestionError"],
                    "aurora_probe_unavailable",
                ) as caught,
            ):
                entry["handler"]({"Records": [self.message()]}, None)
        process.assert_not_called()
        self.assertGreaterEqual(self.elapsed, 50)
        self.assertLessEqual(self.elapsed, 60)
        self.assertTrue(
            all(0 < c.args[0] <= 5 for c in self.sleep.call_args_list)
        )
        self.assertIn("reason=http_503", str(logs.output))
        self.assertIn("attempts=", str(logs.output))
        self.assertNotIn("private-marker", str(logs.output))
        self.assertNotIn(
            "private-marker",
            "".join(traceback.format_exception(caught.exception)),
        )
        self.assertFalse(self.api.method_calls)
        self.assertTrue(
            all(
                c.kwargs["sql"] == "SELECT 1"
                for c in self.probe.execute_statement.call_args_list
            )
        )

    @staticmethod
    def message():
        return {
            "eventSource": "aws:sqs",
            "eventSourceARN": "queue",
            "messageId": "one",
            "body": "private-marker",
        }

    def test_remaining_time_includes_network_time_and_reserves_processing(
        self,
    ):
        entry = self.start()
        context = Mock(spec_set=["get_remaining_time_in_millis"])
        context.get_remaining_time_in_millis.return_value = 70_000

        def slow_read(**kwargs):
            self.advance(4)
            raise ReadTimeoutError(endpoint_url="private-marker")

        self.probe.execute_statement.side_effect = slow_read
        with self.assertRaisesRegex(
            entry["StatementIngestionError"], "aurora_probe_unavailable"
        ):
            entry["handler"]({"Records": [self.message()]}, context)
        self.assertEqual(self.elapsed, 9)  # Two 4s requests, one 1s backoff.
        self.assertFalse(self.api.method_calls)
        context.get_remaining_time_in_millis.return_value = 59_000
        with self.assertRaises(entry["StatementIngestionError"]):
            entry["handler"]({"Records": [self.message()]}, context)
        self.assertEqual(self.elapsed, 9)
        self.assertFalse(self.api.method_calls)

    def test_invalid_request_is_rejected_before_waiting(self):
        entry = self.start()
        for event in (None, {"Records": []}, {"action": "unknown"}):
            with self.assertRaises(entry["StatementIngestionError"]):
                entry["handler"](event, None)
        self.probe.execute_statement.assert_not_called()
        self.assertFalse(self.api.method_calls)

    def test_late_success_leaves_the_batch_for_retry(self):
        entry = self.start()
        context = Mock(spec_set=["get_remaining_time_in_millis"])
        context.get_remaining_time_in_millis.return_value = 65_000

        def late_response(**kwargs):
            self.advance(6)
            return _RESULT

        self.probe.execute_statement.side_effect = late_response
        with (
            self.assertLogs(aurora_client.logger, level="WARNING") as logs,
            self.assertRaisesRegex(
                entry["StatementIngestionError"], "aurora_probe_unavailable"
            ),
        ):
            entry["handler"]({"Records": [self.message()]}, context)
        self.assertIn("reason=time_budget_exhausted", str(logs.output))
        self.sleep.assert_not_called()
        self.assertFalse(self.api.method_calls)

    def test_warm_batch_rechecks_after_pause_once_for_the_whole_batch(self):
        entry = self.start()
        self.probe.execute_statement.side_effect = [
            _RESULT,
            aws_error("DatabaseUnavailableException"),
            aws_error("ThrottlingException"),
            _RESULT,
        ]
        batch = {
            "Records": [self.message(), dict(self.message(), messageId="two")]
        }
        with patch.object(
            entry["BOOK_KEEPER"], "process_message", return_value=1
        ) as process:
            for _ in range(2):
                self.assertEqual(
                    entry["handler"](batch, None), {"processed_statements": 2}
                )
        self.assertEqual(process.call_count, 4)
        self.assertEqual(self.probe.execute_statement.call_count, 4)
        self.assertEqual(self.elapsed, 3)
        self.ssm.get_parameter.assert_called_once()
        self.assertEqual(self.factory.call_count, 3)
        self.assertFalse(self.api.method_calls)

    def test_parameter_timeout_stops_before_creating_data_client(self):
        self.ssm.get_parameter.side_effect = ReadTimeoutError(
            endpoint_url="private-marker"
        )
        self.assert_startup_error("aurora_parameter_unavailable")
        self.sleep.assert_called_once()
        self.assertEqual(self.ssm.get_parameter.call_count, 2)
        self.ssm.close.assert_called_once_with()
        self.factory.assert_called_once()

    def test_commit_timeout_never_replays_transaction(self):
        client = self.start(_CONFIG)["AURORA_CLIENT"]
        self.api.begin_transaction.return_value = {"transactionId": "tx"}
        self.api.commit_transaction.side_effect = ReadTimeoutError(
            endpoint_url="private-marker"
        )
        with self.assertRaises(ReadTimeoutError), client.transaction() as tx:
            client.execute_statement(
                "UPDATE example SET flag = true", transaction_id=tx
            )
        self.api.begin_transaction.assert_called_once()
        self.api.execute_statement.assert_called_once()
        self.api.commit_transaction.assert_called_once()
        self.sleep.assert_not_called()

    def test_permissions_and_missing_parameters_fail_immediately(self):
        for code, reason in (
            ("AccessDeniedException", "aws_access_denied"),
            ("ParameterNotFound", "aurora_parameter_not_found"),
        ):
            with self.subTest(code=code):
                self.ssm.get_parameter.reset_mock()
                self.ssm.get_parameter.side_effect = aws_error(code)
                self.assert_startup_error(reason)
                self.ssm.get_parameter.assert_called_once()
        self.sleep.assert_not_called()
        self.probe.execute_statement.assert_not_called()

    def test_bad_configurations_are_distinguishable(self):
        self.assert_startup_error(
            "aurora_connection_invalid_json", "private-marker"
        )
        self.assert_startup_error(
            "aurora_connection_missing_fields", '{"region":"private-marker"}'
        )
        self.ssm.get_parameter.return_value["Parameter"]["Type"] = "String"
        self.assert_startup_error("aurora_parameter_not_secure")
        self.sleep.assert_not_called()

    def test_paused_database_waits_on_first_use_instead_of_import(self):
        paused = aws_error("DatabaseResumingException", 503)
        entry = self.start()
        self.probe.execute_statement.assert_not_called()
        self.probe.execute_statement.side_effect = [paused, _RESULT]
        self.assertEqual(
            entry["handler"]({}, None), {"aurora_connected": True}
        )
        self.sleep.assert_called_once_with(1)
        self.assertFalse(self.api.method_calls)

    def test_denied_probe_is_fatal_on_the_first_and_on_a_warm_invocation(self):
        denied = aws_error("AccessDeniedException", 403)
        self.probe.execute_statement.side_effect = [denied, _RESULT, denied]
        entry = self.start()
        batch = {"Records": [self.message()]}
        with self.assertRaisesRegex(
            entry["StatementIngestionError"], "aws_access_denied"
        ):
            entry["handler"](batch, None)
        entry["handler"]({}, None)
        with self.assertRaisesRegex(
            entry["StatementIngestionError"], "aws_access_denied"
        ):
            entry["handler"](batch, None)
        self.sleep.assert_not_called()
        self.assertFalse(self.api.method_calls)

    def test_wrong_probe_result_after_resume_never_allows_writes(self):
        self.probe.execute_statement.side_effect = [
            aws_error("DatabaseResumingException"),
            {"records": [[{"longValue": 0}]]},
        ]
        entry = self.start()
        with self.assertRaisesRegex(
            entry["StatementIngestionError"], "aurora_probe_invalid_result"
        ):
            entry["handler"]({"Records": [self.message()]}, None)
        self.sleep.assert_called_once_with(1)
        self.assertFalse(self.api.method_calls)
