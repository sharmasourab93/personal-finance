"""Start the monthly ledger job, or continue the one that did not finish."""

import logging
import os
from contextlib import AbstractContextManager, nullcontext
from time import monotonic
from typing import Any

from book_keeper.database_writer.aurora_client import AuroraClient
from ledger.errors import LedgerError, describe, location
from ledger.logs import log_event
from ledger.metrics import Metrics
from ledger.runner import Runner, RunReport, StageFailed
from ledger.stages import build_stages
from ledger.storage.database import Database
from ledger.storage.run_log import AuroraRunLog

logger = logging.getLogger(__name__)

# A paused Aurora usually needs seconds, but sometimes minutes. This leaves ten
# minutes of the Lambda for the work.
SECONDS_TO_WAKE_UP = 300
#   run           every new row. It resumes a run that did not finish.
#   check         the same, but nothing is saved
#   open records  only the records that failed or wait
#   abandon       give up a run that did not finish
ACTIONS = ("run", "check", "open records", "abandon")


class LedgerJobError(RuntimeError):
    """The job failed. The text holds only the stage and a fixed reason."""


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    metrics = Metrics(os.environ.get("ENVIRONMENT", "dev"))
    try:
        action, started_by = _read(event)
        log_event(
            logger,
            "ledger_requested",
            action=action,
            started_by=started_by,
            code_version=os.environ.get("CODE_VERSION", "local"),
        )
        began = monotonic()
        client = AuroraClient()
        # Nothing is claimed before the database answers, so a database that
        # stays asleep leaves no run behind.
        client.wait_until_ready(timeout_seconds=SECONDS_TO_WAKE_UP)
        log_event(
            logger,
            "database_ready",
            seconds=round(monotonic() - began, 1),
        )
        return _start(Database(client), action, started_by, metrics, context)
    except StageFailed as error:
        # The runner has already sent the metrics.
        raise LedgerJobError(str(error)) from None
    except Exception as error:
        failure = describe(error)
        log_event(
            logger,
            "ledger_start_failed",
            level=logging.ERROR,
            reason_code=failure.code,
            error_type=type(error).__name__,
            location=location(error),
        )
        metrics.stage("start", StageFailed=1)
        metrics.run(RunFailed=1)
        raise LedgerJobError(f"start: {failure.code}") from None


def _read(event: object) -> tuple[str, str]:
    """Refuse anything unknown, so that a typing mistake starts nothing."""
    if not isinstance(event, dict) or event.keys() - {"action", "started_by"}:
        raise LedgerError("invalid_event")
    action = event.get("action", "run")
    started_by = event.get("started_by", "person")
    if action not in ACTIONS or started_by not in ("person", "schedule"):
        raise LedgerError("invalid_event")
    return action, started_by


def _start(
    database: Database,
    action: str,
    started_by: str,
    metrics: Metrics,
    context: Any,
) -> dict[str, Any]:
    log = AuroraRunLog(database)
    if action == "abandon":
        state = "abandoned" if log.abandon() else "nothing_to_do"
        log_event(logger, "ledger_finished", state=state)
        return {"state": state}
    saving: AbstractContextManager[None] = nullcontext()
    if action == "check":
        saving = database.rehearsal()
        # A rehearsal must not count as a run.
        metrics = Metrics("check", write=lambda line: None)
    runner = Runner(
        build_stages(database),
        log,
        metrics,
        version=os.environ.get("CODE_VERSION", "local"),
        seconds_left=lambda: context.get_remaining_time_in_millis() / 1000,
    )
    kind = "open records" if action == "open records" else "full"
    with saving:
        report = runner.run(kind, started_by)
    answer = _answer(report) | {"saved": action != "check"}
    log_event(logger, "ledger_finished", **answer)
    return answer


def _answer(report: RunReport) -> dict[str, Any]:
    return {
        "state": report.state,
        "run_id": report.run_id,
        "resumed": report.resumed,
        "stages": {
            name: result.counts for name, result in report.stages.items()
        },
        "summary": report.summary,
    }
