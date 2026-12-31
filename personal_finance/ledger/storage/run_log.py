"""Store the progress of a run. This is also the lock and the resume point."""

import json
import logging
from collections.abc import Sequence
from contextlib import AbstractContextManager

from ledger.errors import RunLost
from ledger.logs import log_event
from ledger.models import OpenRecord, Run, SourceKey, StageResult
from ledger.runner import Stage
from ledger.storage.database import Database, to_json

logger = logging.getLogger(__name__)

# Longer than Lambda can run, so a crashed run never overlaps its next start.
_UNTIL = "clock_timestamp() + interval '20 minutes'"


class AuroraRunLog:
    def __init__(self, database: Database) -> None:
        self._db = database

    def transaction(self) -> AbstractContextManager[None]:
        return self._db.transaction()

    def claim(
        self, kind: str, started_by: str, version: str, stages: Sequence[Stage]
    ) -> Run | None:
        """Continue the unfinished run or begin a new one. None means busy."""
        with self._db.transaction():
            unfinished = self._db.rows(
                """SELECT run_id, kind, state = 'running'
                          AND running_until > clock_timestamp() AS is_busy
                   FROM ledger.runs
                   WHERE state IN ('running', 'failed') FOR UPDATE"""
            )
            if unfinished and unfinished[0]["is_busy"]:
                return None
            if unfinished and (kind, unfinished[0]["kind"]) == (
                "full",
                "open records",
            ):
                # A full run does all of its work, and adds the new rows.
                log_event(
                    logger,
                    "unfinished_run_replaced",
                    run_id=unfinished[0]["run_id"],
                )
                self._db.change(
                    """UPDATE ledger.runs
                       SET state = 'abandoned', running_until = NULL,
                           finished_at = clock_timestamp()
                       WHERE run_id = CAST(:run_id AS bigint)""",
                    run_id=unfinished[0]["run_id"],
                )
            elif unfinished:
                run_id = unfinished[0]["run_id"]
                self._db.change(
                    f"""UPDATE ledger.runs
                        SET state = 'running', attempts = attempts + 1,
                            running_until = {_UNTIL}, code_version = :version
                        WHERE run_id = CAST(:run_id AS bigint)""",
                    run_id=run_id,
                    version=version,
                )
                return self._read(run_id)
            # Another start can win between the two statements.
            created = self._db.rows(
                f"""INSERT INTO ledger.runs
                        (kind, started_by, code_version, running_until)
                    VALUES (:kind, :started_by, :version, {_UNTIL})
                    ON CONFLICT DO NOTHING RETURNING run_id""",
                kind=kind,
                started_by=started_by,
                version=version,
            )
            if not created:
                return None
            run_id = created[0]["run_id"]
            self._db.change(
                """INSERT INTO ledger.run_stages
                       (run_id, stage, position, output_table)
                   SELECT CAST(:run_id AS bigint), stage, position,
                          output_table
                   FROM jsonb_to_recordset(CAST(:items AS jsonb))
                       AS r(stage text, position integer, output_table text)""",
                run_id=run_id,
                items=to_json(
                    {
                        "stage": stage.name,
                        "position": position,
                        "output_table": stage.output_table,
                    }
                    for position, stage in enumerate(stages, 1)
                ),
            )
            return self._read(run_id)

    def _read(self, run_id: int) -> Run:
        (run,) = self._db.rows(
            """SELECT run_id, kind, cutoff, attempts,
                      coalesce(summary, '{}') AS summary
               FROM ledger.runs
               WHERE run_id = CAST(:run_id AS bigint)""",
            run_id=run_id,
        )
        stages = self._db.rows(
            """SELECT stage, state FROM ledger.run_stages
               WHERE run_id = CAST(:run_id AS bigint) ORDER BY position""",
            run_id=run_id,
        )
        return Run(
            **run,
            stages=tuple((item["stage"], item["state"]) for item in stages),
        )

    def begin_stage(self, run: Run, stage: str) -> None:
        with self._db.transaction():
            self._hold(run)
            self._db.change(
                f"""UPDATE ledger.runs SET running_until = {_UNTIL}
                    WHERE run_id = CAST(:run_id AS bigint)""",
                run_id=run.run_id,
            )
            # A lost answer can hide that the stage was saved.
            self._db.change(
                """UPDATE ledger.run_stages
                   SET state = 'running', attempts = attempts + 1,
                       started_at = clock_timestamp(), finished_at = NULL,
                       reason_code = NULL
                   WHERE run_id = CAST(:run_id AS bigint) AND stage = :stage
                     AND state <> 'done'""",
                run_id=run.run_id,
                stage=stage,
            )

    def is_done(self, run: Run, stage: str) -> bool:
        self._hold(run)
        (found,) = self._db.rows(
            """SELECT state = 'done' AS is_done FROM ledger.run_stages
               WHERE run_id = CAST(:run_id AS bigint) AND stage = :stage""",
            run_id=run.run_id,
            stage=stage,
        )
        return found["is_done"]

    def finish_stage(self, run: Run, stage: str, result: StageResult) -> None:
        self._save_open_records(run, stage, result.open_records)
        counts = result.counts
        self._db.change(
            f"""UPDATE ledger.run_stages
                SET state = 'done', finished_at = clock_timestamp(),
                    {", ".join(
                        f"{name} = CAST(:{name} AS integer)" for name in counts
                    )}
                WHERE run_id = CAST(:run_id AS bigint) AND stage = :stage""",
            run_id=run.run_id,
            stage=stage,
            **counts,
        )
        if result.summary:
            # The run can still stop before it is finished.
            self._db.change(
                """UPDATE ledger.runs SET summary = CAST(:summary AS jsonb)
                   WHERE run_id = CAST(:run_id AS bigint)""",
                run_id=run.run_id,
                summary=json.dumps(dict(result.summary)),
            )

    def fail_stage(
        self, run: Run, stage: str, reason_code: str, *, start_over: bool
    ) -> None:
        with self._db.transaction():
            self._hold(run)
            if start_over:
                log_event(
                    logger, "next_start_repeats_all_stages", run_id=run.run_id
                )
                self._db.change(
                    """UPDATE ledger.run_stages
                       SET state = 'pending', finished_at = NULL
                       WHERE run_id = CAST(:run_id AS bigint)
                         AND state = 'done'""",
                    run_id=run.run_id,
                )
            # The start and the finish of a run are not stages.
            self._db.change(
                """UPDATE ledger.run_stages
                   SET state = 'failed', reason_code = :reason_code,
                       finished_at = clock_timestamp()
                   WHERE run_id = CAST(:run_id AS bigint) AND stage = :stage
                     AND state <> 'done'""",
                run_id=run.run_id,
                stage=stage,
                reason_code=reason_code,
            )
            self._db.change(
                """UPDATE ledger.runs
                   SET state = 'failed', running_until = NULL
                   WHERE run_id = CAST(:run_id AS bigint)""",
                run_id=run.run_id,
            )

    def finish_run(self, run: Run, summary: dict[str, int]) -> None:
        with self._db.transaction():
            self._hold(run)
            self._db.change(
                """UPDATE ledger.runs
                   SET state = 'completed', running_until = NULL,
                       finished_at = clock_timestamp(),
                       summary = CAST(:summary AS jsonb)
                   WHERE run_id = CAST(:run_id AS bigint)""",
                run_id=run.run_id,
                summary=json.dumps(summary),
            )

    def abandon(self) -> bool:
        """Give up the unfinished run, so that the next start is a new one."""
        return bool(self._db.change("""UPDATE ledger.runs
                   SET state = 'abandoned', running_until = NULL,
                       finished_at = clock_timestamp()
                   WHERE state = 'failed'
                      OR (state = 'running'
                          AND running_until <= clock_timestamp())"""))

    def open_keys(self, run: Run) -> frozenset[SourceKey]:
        """Include what this run already solved, for its later stages."""
        return frozenset(
            (item["source_table"], item["source_key"])
            for item in self._db.pages(
                """SELECT DISTINCT source_table, source_key,
                          source_table || ' ' || source_key AS place
                   FROM ledger.open_records
                   WHERE state IN ('failed', 'waiting')
                      OR (state = 'solved'
                          AND last_tried >= CAST(:cutoff AS timestamptz))""",
                "place",
                cutoff=run.cutoff,
            )
        )

    def _hold(self, run: Run) -> None:
        """Lock the run, and stop when a newer start has taken it over."""
        held = self._db.rows(
            """SELECT run_id FROM ledger.runs
               WHERE run_id = CAST(:run_id AS bigint)
                 AND attempts = CAST(:attempts AS integer)
                 AND state = 'running'
               FOR UPDATE""",
            run_id=run.run_id,
            attempts=run.attempts,
        )
        if not held:
            raise RunLost("run_taken_over")

    def _save_open_records(
        self, run: Run, stage: str, records: Sequence[OpenRecord]
    ) -> None:
        """Every open record was tried, so one that is not here is solved."""
        solved = self._db.change(
            """UPDATE ledger.open_records
               SET state = 'solved', last_tried = clock_timestamp()
               WHERE stage = :stage AND state IN ('failed', 'waiting')
                 AND NOT EXISTS (
                     SELECT 1 FROM jsonb_to_recordset(CAST(:items AS jsonb))
                         AS r(source_table text, source_key text)
                     WHERE r.source_table = open_records.source_table
                       AND r.source_key = open_records.source_key
                 )""",
            stage=stage,
            items=to_json(_place(record) for record in records),
        )
        self._db.change_many(
            """INSERT INTO ledger.open_records
                   (source_table, source_key, stage, state, reason_code)
               SELECT source_table, source_key, stage, state, reason_code
               FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(source_table text, source_key text, stage text,
                        state text, reason_code text)
               ON CONFLICT (source_table, source_key, stage) DO UPDATE
               SET state = excluded.state, reason_code = excluded.reason_code,
                   attempts = open_records.attempts + 1,
                   last_tried = clock_timestamp()
               WHERE open_records.state <> 'ignored'""",
            [
                {
                    **_place(record),
                    "stage": stage,
                    "state": record.state,
                    "reason_code": record.reason_code,
                }
                for record in records
            ],
        )
        log_event(
            logger,
            "open_records_saved",
            stage=stage,
            still_open=len(records),
            solved=solved,
        )


def _place(record: OpenRecord) -> dict[str, str]:
    table, key = record.source
    return {"source_table": table, "source_key": key}
