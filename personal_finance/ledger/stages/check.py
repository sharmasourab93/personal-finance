"""Check that nothing is lost, and count what a person must decide."""

from ledger.errors import StartOver
from ledger.models import OpenRecord, RunContext, StageResult
from ledger.storage.checks import CheckStore


class CheckLedger:
    name = "check"
    output_table = None

    def __init__(self, checks: CheckStore) -> None:
        self._checks = checks

    def run(self, context: RunContext) -> StageResult:
        # A run of the open records does not add the new rows.
        if context.only is None and self._checks.missing_rows(context.cutoff):
            # A statement can be saved while the rows are read.
            raise StartOver("source_rows_missing")
        wrong = tuple(
            OpenRecord(source, "parts_do_not_add_up")
            for source in self._checks.wrong_parts()
        )
        summary = self._checks.summary() | {"splits_that_differ": len(wrong)}
        return StageResult(
            records_read=summary["transactions"],
            open_records=wrong,
            summary=summary,
        )
