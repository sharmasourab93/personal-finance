"""Run the stages in order. Resume, lock, log and retry, and nothing else."""

import logging
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, field, replace
from time import monotonic, sleep
from typing import Protocol

from ledger.errors import (
    Failure,
    LedgerError,
    RunLost,
    StartOver,
    describe,
    location,
)
from ledger.logs import log_event
from ledger.metrics import Metrics
from ledger.models import Run, RunContext, SourceKey, StageResult

logger = logging.getLogger(__name__)

ATTEMPTS = 3
# Do not begin a stage that Lambda could stop halfway.
SECONDS_FOR_A_STAGE = 90
# More failed records than this point to a mistake in the code.
FAILED_SHARE = 0.05
FAILED_MINIMUM = 10


class Stage(Protocol):
    """One step of the job. Running it twice must not add anything twice."""

    name: str
    output_table: str | None

    def run(self, context: RunContext) -> StageResult: ...


class RunLog(Protocol):
    """Where the progress of a run is stored."""

    def transaction(self) -> AbstractContextManager[object]: ...
    def claim(
        self, kind: str, started_by: str, version: str, stages: Sequence[Stage]
    ) -> Run | None: ...
    def begin_stage(self, run: Run, stage: str) -> None: ...
    def is_done(self, run: Run, stage: str) -> bool: ...
    def finish_stage(
        self, run: Run, stage: str, result: StageResult
    ) -> None: ...
    def fail_stage(
        self, run: Run, stage: str, reason_code: str, *, start_over: bool
    ) -> None: ...
    def finish_run(self, run: Run, summary: dict[str, int]) -> None: ...
    def open_keys(self, run: Run) -> frozenset[SourceKey]: ...


class StageFailed(RuntimeError):
    """The run stopped. The text names the stage and a fixed reason."""

    def __init__(self, stage: str, reason_code: str) -> None:
        super().__init__(f"{stage}: {reason_code}")
        self.stage = stage
        self.reason_code = reason_code


@dataclass(frozen=True, slots=True)
class RunReport:
    state: str
    run_id: int | None = None
    # An earlier run was finished first.
    resumed: bool = False
    stages: dict[str, StageResult] = field(default_factory=dict)
    summary: dict[str, int] = field(default_factory=dict)


class Runner:
    def __init__(
        self,
        stages: Sequence[Stage],
        log: RunLog,
        metrics: Metrics,
        *,
        version: str,
        seconds_left: Callable[[], float] = lambda: float("inf"),
        pause: Callable[[float], None] = sleep,
    ) -> None:
        self._stages = {stage.name: stage for stage in stages}
        if len(self._stages) != len(stages):
            raise ValueError("Two stages have the same name")
        self._log = log
        self._metrics = metrics
        self._version = version
        self._seconds_left = seconds_left
        self._pause = pause

    def run(self, kind: str = "full", started_by: str = "person") -> RunReport:
        """Finish the run that stopped, if there is one, then do a new run.

        A continued run keeps its old cutoff, so it leaves out everything that
        arrived after it began. Only a new run adds those rows.
        """
        report = self._run_once(kind, started_by)
        if kind == "full" and report.state == "completed" and report.resumed:
            log_event(logger, "ledger_new_rows_follow", run_id=report.run_id)
            report = replace(self._run_once(kind, started_by), resumed=True)
        return report

    def _run_once(self, kind: str, started_by: str) -> RunReport:
        """Begin a new run, or continue the one that did not finish."""
        began = monotonic()
        run = self._log.claim(
            kind, started_by, self._version, list(self._stages.values())
        )
        if run is None:
            log_event(logger, "ledger_run_in_progress", level=logging.WARNING)
            return RunReport("busy")

        log_event(
            logger,
            "ledger_run_resumed" if run.attempts > 1 else "ledger_run_started",
            run_id=run.run_id,
            kind=run.kind,
            attempt=run.attempts,
            stages_done=sum(state == "done" for _, state in run.stages),
            stages=len(run.stages),
        )
        results: dict[str, StageResult] = {}
        summary = dict(run.summary)
        stage = "start"
        try:
            context = self._context(run)
            for stage, state in run.stages:
                if state == "done":
                    log_event(logger, "ledger_stage_skipped", stage=stage)
                    continue
                result = self._run_stage(run, stage, context)
                if result is not None:
                    results[stage] = result
                    summary.update(result.summary)
            stage = "finish"
            self._log.finish_run(run, summary)
        except Exception as error:
            raise self._stop(run, stage, error) from None
        seconds = monotonic() - began
        log_event(
            logger,
            "ledger_run_completed",
            run_id=run.run_id,
            seconds=round(seconds, 1),
        )
        self._metrics.run(RunFailed=0, RunCompleted=1, Seconds=seconds)
        return RunReport(
            "completed", run.run_id, run.attempts > 1, results, summary
        )

    def _context(self, run: Run) -> RunContext:
        if run.kind == "full":
            return RunContext(run.cutoff, None)
        only = self._log.open_keys(run)
        log_event(logger, "ledger_open_records_selected", records=len(only))
        return RunContext(run.cutoff, only)

    def _run_stage(
        self, run: Run, name: str, context: RunContext
    ) -> StageResult | None:
        """Try a stage again only when the cause can go away by itself."""
        stage = self._stages.get(name)
        if stage is None:
            # The code changed after the run began.
            raise LedgerError("stage_missing")
        for attempt in range(1, ATTEMPTS + 1):
            if self._seconds_left() < SECONDS_FOR_A_STAGE:
                raise LedgerError("out_of_time")
            log_event(
                logger, "ledger_stage_started", stage=name, attempt=attempt
            )
            began = monotonic()
            try:
                result = self._save_stage(run, stage, context)
            except Exception as error:
                failure = describe(error)
                if not failure.can_retry or attempt == ATTEMPTS:
                    raise
                self._report("ledger_stage_retried", run, name, failure, error)
                self._pause(5 * attempt)
                continue
            if result is None:
                # An earlier attempt was saved, and only its answer was lost.
                log_event(logger, "ledger_stage_already_saved", stage=name)
            else:
                seconds = monotonic() - began
                log_event(
                    logger,
                    "ledger_stage_finished",
                    stage=name,
                    seconds=round(seconds, 1),
                    **result.counts,
                    reasons=Counter(
                        record.reason_code for record in result.open_records
                    ),
                )
                self._metrics.stage(
                    name,
                    StageFailed=0,
                    Seconds=seconds,
                    Added=result.added,
                    Changed=result.changed,
                    Waiting=result.count("waiting"),
                    FailedRecords=result.count("failed"),
                )
            return result
        raise AssertionError("The attempts ended without a result")

    def _save_stage(
        self, run: Run, stage: Stage, context: RunContext
    ) -> StageResult | None:
        """Save the results and the done mark together."""
        self._log.begin_stage(run, stage.name)
        with self._log.transaction():
            # This waits for an earlier attempt whose answer was lost. If that
            # one was saved after all, there is nothing left to do.
            if self._log.is_done(run, stage.name):
                return None
            result = stage.run(context)
            _refuse_many_failures(result)
            self._log.finish_stage(run, stage.name, result)
        return result

    def _stop(self, run: Run, stage: str, error: Exception) -> StageFailed:
        failure = describe(error)
        self._report("ledger_stage_failed", run, stage, failure, error)
        self._metrics.stage(stage, StageFailed=1)
        self._metrics.run(RunFailed=1)
        if not isinstance(error, RunLost):
            # The database can be the problem. The run then stays marked as
            # running until its time ends, and can be resumed after that.
            with suppress(Exception):
                self._log.fail_stage(
                    run,
                    stage,
                    failure.code,
                    start_over=isinstance(error, StartOver),
                )
        return StageFailed(stage, failure.code)

    @staticmethod
    def _report(
        event: str, run: Run, stage: str, failure: Failure, error: Exception
    ) -> None:
        log_event(
            logger,
            event,
            level=logging.ERROR,
            run_id=run.run_id,
            attempt=run.attempts,
            stage=stage,
            reason_code=failure.code,
            error_type=type(error).__name__,
            location=location(error),
        )


def _refuse_many_failures(result: StageResult) -> None:
    failed = result.count("failed")
    if failed >= FAILED_MINIMUM and failed > FAILED_SHARE * (
        result.records_read
    ):
        raise LedgerError("too_many_failed_records")
