"""Check that nothing is lost, and count what a person must decide."""

from ledger.errors import LedgerError
from ledger.models import RunContext, StageResult
from ledger.storage.checks import CheckStore


class CheckLedger:
    name = "check"
    output_table = None

    def __init__(self, checks: CheckStore) -> None:
        self._checks = checks

    def run(self, context: RunContext) -> StageResult:
        # A run of the open records does not add the new rows.
        if context.only is None and self._checks.missing_rows(context.cutoff):
            raise LedgerError("source_rows_missing")
        summary = self._checks.summary()
        return StageResult(
            records_read=summary["transactions"], summary=summary
        )
