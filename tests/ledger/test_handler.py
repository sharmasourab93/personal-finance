"""The Lambda entry point, without a database."""

import json
import os
from contextlib import nullcontext, redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from book_keeper.database_writer import aurora_client
from book_keeper.database_writer.aurora_client import AuroraStartupError
from ledger import lambda_handler
from ledger.models import StageResult
from ledger.runner import RunReport, StageFailed

_CONTEXT = SimpleNamespace(get_remaining_time_in_millis=lambda: 900_000)


class HandlerTests(TestCase):
    def setUp(self):
        self.client = Mock()
        self.enterContext(
            patch.object(
                lambda_handler, "AuroraClient", return_value=self.client
            )
        )
        self.runner = self.enterContext(
            patch.object(lambda_handler, "Runner")
        ).return_value
        self.runner.run.return_value = RunReport(
            "completed", 3, False, {"a": StageResult(added=2)}, {"not_sure": 1}
        )
        self.database = self.enterContext(
            patch.object(lambda_handler, "Database")
        ).return_value
        self.database.rehearsal = Mock(side_effect=nullcontext)

    def call(self, event):
        output = StringIO()
        with redirect_stdout(output):
            try:
                return lambda_handler.handler(event, _CONTEXT), output
            except lambda_handler.LedgerJobError as error:
                return error, output

    def test_a_run_answers_with_counts(self):
        answer, _ = self.call({"started_by": "schedule"})
        self.runner.run.assert_called_once_with("full", "schedule")
        self.assertEqual(answer["stages"]["a"]["added"], 2)
        self.assertTrue(answer["saved"])
        self.database.rehearsal.assert_not_called()

    def test_a_check_saves_nothing(self):
        answer, _ = self.call({"action": "check"})
        self.assertFalse(answer["saved"])
        self.database.rehearsal.assert_called_once_with()

    def test_open_records(self):
        self.call({"action": "open records"})
        self.runner.run.assert_called_once_with("open records", "person")

    def test_an_unknown_event_starts_nothing(self):
        for event in (
            None,
            {"action": "delete"},
            {"acton": "check"},
            {"started_by": "someone"},
        ):
            with self.subTest(event), self.assertLogs(level="ERROR"):
                error, output = self.call(event)
                self.assertEqual(str(error), "start: invalid_event")
                self.assertIn('"StageFailed": 1', output.getvalue())
        self.runner.run.assert_not_called()

    def test_a_database_that_does_not_wake_up_is_reported(self):
        self.client.wait_until_ready.side_effect = AuroraStartupError(
            "aurora_probe_unavailable"
        )
        with self.assertLogs(level="ERROR"):
            error, output = self.call({})
        self.assertEqual(str(error), "start: aurora_probe_unavailable")
        first = json.loads(output.getvalue().splitlines()[0])
        self.assertEqual(first["Stage"], "start")
        self.assertEqual(
            first["_aws"]["CloudWatchMetrics"][0]["Dimensions"],
            [["Environment", "Stage"]],
        )

    def test_a_failed_stage_is_named_once(self):
        self.runner.run.side_effect = StageFailed("a", "database_busy")
        error, output = self.call({})
        self.assertEqual(str(error), "a: database_busy")
        # The runner sends these metrics, so the handler does not repeat them.
        self.assertEqual(output.getvalue(), "")


class SleepingAurora:
    """Answer like a paused cluster until it is awake, on a clock of its own."""

    def __init__(self, awake_after):
        self.awake_after = awake_after
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def execute_statement(self, **request):
        self.now += 0.1
        if self.now < self.awake_after:
            raise ClientError(
                {"Error": {"Code": "DatabaseResumingException"}},
                "ExecuteStatement",
            )
        return {"records": [[{"longValue": 1}]]}


class WakeUpTests(TestCase):
    def start(self, awake_after):
        aurora = SleepingAurora(awake_after)
        connection = dict.fromkeys(
            ("region", "cluster_arn", "database_name", "secret_arn"), "example"
        )
        with (
            patch.dict(os.environ, AURORA_CONNECTION=json.dumps(connection)),
            patch.object(aurora_client.boto3, "client", return_value=aurora),
            patch.object(aurora_client, "monotonic", lambda: aurora.now),
            patch.object(aurora_client, "sleep", aurora.sleep),
            patch.object(lambda_handler, "_start") as start,
            redirect_stdout(StringIO()),
            self.assertLogs(level="WARNING"),
        ):
            try:
                lambda_handler.handler({}, _CONTEXT)
            except lambda_handler.LedgerJobError as error:
                start.assert_not_called()
                return str(error)
            start.assert_called_once()
            return "started"

    def test_the_job_waits_until_a_paused_database_is_awake(self):
        for seconds in (5, 60, 280):
            with self.subTest(seconds):
                self.assertEqual(self.start(seconds), "started")

    def test_a_database_that_stays_asleep_starts_no_run(self):
        self.assertEqual(self.start(3600), "start: aurora_probe_unavailable")

    def test_waiting_leaves_most_of_the_time_for_the_work(self):
        limit = _CONTEXT.get_remaining_time_in_millis() / 1000
        self.assertLess(lambda_handler.SECONDS_TO_WAKE_UP, limit / 2)
