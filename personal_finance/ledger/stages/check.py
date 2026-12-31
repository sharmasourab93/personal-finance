"""Check that nothing is lost, and count what a person must decide."""

import logging

from ledger.errors import StartOver
from ledger.logs import log_event
from ledger.models import OpenRecord, RunContext, StageResult
from ledger.storage.checks import CheckStore

logger = logging.getLogger(__name__)


class CheckLedger:
    name = "check"
    output_table = None

    def __init__(self, checks: CheckStore) -> None:
        self._checks = checks

    def run(self, context: RunContext) -> StageResult:
        # A run of the open records does not add the new rows.
        if context.only is None:
            missing = self._checks.missing_rows(context.cutoff)
            if missing:
                # A statement can be saved while the rows are read.
                log_event(
                    logger,
                    "source_rows_missing",
                    level=logging.WARNING,
                    rows=missing,
                )
                raise StartOver("source_rows_missing")
        wrong = tuple(
            OpenRecord(source, "parts_do_not_add_up")
            for source in self._checks.wrong_parts()
        )
        found: dict[str, dict[str, int]] = {"LOOK": {}, "NOT CHECKED": {}}
        for name, result, number in self._checks.results():
            if result in found:
                found[result][name.replace(" ", "_")] = number
        log_event(
            logger,
            "checks_compared",
            look=found["LOOK"],
            not_checked=found["NOT CHECKED"],
        )
        summary = self._checks.summary() | {
            "splits_that_differ": len(wrong),
            "balances_that_differ": found["LOOK"].get("account_balance", 0),
            # Without these, zero differences could mean that nothing was
            # compared.
            "balances_not_checked": found["NOT CHECKED"].get(
                "account_balance", 0
            ),
            "checks_to_look_at": sum(found["LOOK"].values()),
        }
        log_event(logger, "ledger_checked", **summary)
        return StageResult(
            records_read=summary["transactions"],
            open_records=wrong,
            summary=summary,
        )
