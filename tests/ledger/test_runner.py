"""The runner with invented stages, a log in memory and planned crashes."""

import json
from contextlib import contextmanager
from copy import deepcopy
from unittest import TestCase

from botocore.exceptions import ClientError, ReadTimeoutError

from ledger.errors import LedgerError, RunLost, StartOver
from ledger.metrics import Metrics
from ledger.models import OpenRecord, Run, StageResult
from ledger.runner import Runner, StageFailed


class FakeLog:
    """Keep the state of one run, and undo what a transaction changed."""

    def __init__(self):
        self.stages = {}
        self.saved = []
        self.state = None
        self.attempts = 0
        self.lose_answer = False
        self.summary = {}
        self.finish_errors = []

    @contextmanager
    def transaction(self):
        before = deepcopy((self.stages, self.saved))
        try:
            yield
        except BaseException:
            self.stages, self.saved = before
            raise
        if self.lose_answer:
            self.lose_answer = False
            raise ReadTimeoutError(endpoint_url="private-marker")

    def claim(self, kind, started_by, version, stages):
        if self.state == "running":
            return None
        if self.state != "failed":
            self.stages = {stage.name: "pending" for stage in stages}
            self.attempts = 0
        self.state = "running"
        self.attempts += 1
        return Run(
            1,
            kind,
            "cutoff",
            self.attempts,
            (*self.stages.items(),),
            self.summary,
        )

    def begin_stage(self, run, stage):
        if self.stages[stage] != "done":
            self.stages[stage] = "running"

    def is_done(self, run, stage):
        return self.stages[stage] == "done"

    def finish_stage(self, run, stage, result):
        self.stages[stage] = "done"
        self.summary = dict(result.summary)

    def fail_stage(self, run, stage, reason_code, *, start_over):
        self.state = "failed"
        if start_over:
            self.stages = dict.fromkeys(self.stages, "pending")
        if stage in self.stages:
            self.stages[stage] = reason_code

    def finish_run(self, run, summary):
        if self.finish_errors:
            raise self.finish_errors.pop()
        self.state = "completed"

    def open_keys(self, run):
        return frozenset({("table", "1")})


class FakeStage:
    output_table = "example"

    def __init__(self, name, log, *errors, result=StageResult(added=1)):
        self.name = name
        self.log = log
        self.errors = list(errors)
        self.result = result
        self.contexts = []

    def run(self, context):
        self.contexts.append(context)
        self.log.saved.append(self.name)
        if self.errors:
            raise self.errors.pop(0)
        return self.result


def busy():
    return ClientError(
        {
            "Error": {
                "Code": "DatabaseErrorException",
                "Message": "private-marker; SQLState: 40P01",
            }
        },
        "ExecuteStatement",
    )


class RunnerTests(TestCase):
    def setUp(self):
        self.log = FakeLog()
        self.lines = []
        self.pauses = []

    def runner(self, *stages, **options):
        return Runner(
            stages,
            self.log,
            Metrics("test", self.lines.append),
            version="test",
            pause=self.pauses.append,
            **options,
        )

    def stage(self, name, *errors, **options):
        return FakeStage(name, self.log, *errors, **options)

    def metrics(self, name):
        found = [json.loads(line) for line in self.lines]
        return [
            (item.get("Stage"), item[name]) for item in found if name in item
        ]

    def test_a_normal_run(self):
        report = self.runner(self.stage("a"), self.stage("b")).run()
        self.assertEqual((report.state, report.resumed), ("completed", False))
        self.assertEqual(self.log.saved, ["a", "b"])
        self.assertEqual(self.metrics("StageFailed"), [("a", 0), ("b", 0)])
        self.assertEqual(self.metrics("RunFailed"), [(None, 0)])

    def test_a_crash_stops_the_run_and_the_next_start_resumes_it(self):
        a, c = self.stage("a"), self.stage("c")
        b = self.stage("b", ValueError("private-marker"))
        with self.assertLogs("ledger.runner", "ERROR") as logs:
            with self.assertRaises(StageFailed) as caught:
                self.runner(a, b, c).run()
        self.assertEqual(str(caught.exception), "b: unexpected_error")
        # The work of the failed stage is undone, and no later one ran.
        self.assertEqual(self.log.saved, ["a"])
        self.assertEqual(self.log.stages["b"], "unexpected_error")
        self.assertIn(("b", 1), self.metrics("StageFailed"))
        self.assertEqual(self.metrics("RunFailed"), [(None, 1)])
        self.assertNotIn("private-marker", "".join(logs.output + self.lines))
        report = self.runner(a, b, c).run()
        self.assertTrue(report.resumed)
        # The old run does what is left, and a new one adds what came later.
        self.assertEqual(self.log.saved, ["a", *"bc", *"abc"])
        self.assertEqual(set(report.stages), {"a", "b", "c"})

    def test_only_a_full_run_is_followed_by_another(self):
        stage = self.stage("a", ValueError())
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaises(StageFailed),
        ):
            self.runner(stage).run("open records")
        self.assertTrue(self.runner(stage).run("open records").resumed)
        self.assertEqual(self.log.saved, ["a"])

    def test_too_little_time_for_the_second_run_is_a_failure(self):
        """The rows that came later must not look as if they were added."""
        stage = self.stage("a", ValueError())
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaises(StageFailed),
        ):
            self.runner(stage).run()
        seconds = iter([500, 10])
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaisesRegex(StageFailed, "a: out_of_time"),
        ):
            self.runner(stage, seconds_left=lambda: next(seconds)).run()
        self.assertEqual((self.log.saved, self.log.state), (["a"], "failed"))

    def test_a_run_that_starts_over_repeats_every_stage(self):
        a, b = self.stage("a"), self.stage("b", StartOver("example"))
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaisesRegex(StageFailed, "b: example"),
        ):
            self.runner(a, b).run()
        self.assertTrue(self.runner(a, b).run().resumed)
        self.assertEqual(self.log.saved, ["a", *"ab", *"ab"])

    def test_the_summary_survives_a_failed_finish(self):
        self.log.finish_errors = [ValueError()]
        stage = self.stage("a", result=StageResult(summary={"rows": 3}))
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaisesRegex(StageFailed, "finish: unexpected_error"),
        ):
            self.runner(stage).run()
        self.assertEqual(self.runner(stage).run().summary, {"rows": 3})

    def test_only_a_temporary_problem_is_tried_again(self):
        with self.assertLogs("ledger.runner", "ERROR"):
            self.runner(self.stage("a", busy(), busy())).run()
        self.assertEqual(self.log.saved, ["a"])
        self.assertEqual(self.pauses, [5, 10])
        self.log = FakeLog()
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaisesRegex(StageFailed, "a: database_busy"),
        ):
            self.runner(self.stage("a", busy(), busy(), busy())).run()

    def test_a_lost_answer_does_not_save_twice(self):
        """The stage was saved, but the answer of the database was lost."""
        self.log.lose_answer = True
        with self.assertLogs("ledger.runner", "ERROR"):
            report = self.runner(self.stage("a")).run()
        self.assertEqual(report.state, "completed")
        self.assertEqual(self.log.saved, ["a"])

    def test_one_run_at_a_time(self):
        self.log.state = "running"
        stage = self.stage("a")
        with self.assertLogs("ledger.runner", "WARNING"):
            self.assertEqual(self.runner(stage).run().state, "busy")
        self.assertEqual(self.log.saved, [])

    def test_a_run_that_was_taken_over_changes_nothing(self):
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaisesRegex(StageFailed, "run_taken_over"),
        ):
            self.runner(self.stage("a", RunLost("run_taken_over"))).run()
        self.assertEqual(self.log.state, "running")

    def test_too_little_time_stops_before_the_stage(self):
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaisesRegex(StageFailed, "a: out_of_time"),
        ):
            self.runner(self.stage("a"), seconds_left=lambda: 10).run()
        self.assertEqual((self.log.saved, self.log.state), ([], "failed"))

    def test_many_failed_records_stop_the_stage(self):
        def result(failed, read):
            return StageResult(
                records_read=read,
                open_records=(OpenRecord(("t", "1"), "example"),) * failed,
            )

        for failed, read, stops in (
            (9, 9, False),
            (10, 200, False),
            (10, 199, True),
        ):
            with self.subTest(failed=failed, read=read):
                self.log = FakeLog()
                runner = self.runner(
                    self.stage("a", result=result(failed, read))
                )
                if not stops:
                    runner.run()
                    continue
                with (
                    self.assertLogs("ledger.runner", "ERROR"),
                    self.assertRaisesRegex(StageFailed, "too_many_failed"),
                ):
                    runner.run()

    def test_a_stage_that_the_code_no_longer_has(self):
        with self.assertLogs("ledger.runner", "ERROR"):
            with self.assertRaises(StageFailed):
                self.runner(self.stage("old", LedgerError("example"))).run()
            with self.assertRaisesRegex(StageFailed, "stage_missing"):
                self.runner(self.stage("new")).run()

    def test_open_records_limit_the_stages(self):
        stage = self.stage("a")
        self.runner(stage).run("open records")
        context = stage.contexts[0]
        self.assertTrue(context.includes(("table", "1")))
        self.assertFalse(context.includes(("table", "2")))

    def test_two_stages_need_two_names(self):
        with self.assertRaises(ValueError):
            self.runner(self.stage("a"), self.stage("a"))
