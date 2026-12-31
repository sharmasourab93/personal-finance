"""Send statements to Aurora. Rows go in and out as JSON."""

import json
import logging
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from decimal import Decimal
from itertools import batched
from time import monotonic
from typing import Any, Protocol

from ledger.errors import describe
from ledger.logs import log_event

logger = logging.getLogger(__name__)

# One answer of the Data API is limited to 1 MiB.
ROWS_PER_PAGE = 1000
ROWS_PER_WRITE = 500


class Client(Protocol):
    """The part of the Aurora client that the ledger uses."""

    def transaction(self) -> Any: ...
    def execute_statement(
        self,
        sql: str,
        *,
        parameters: list[dict[str, Any]] | None = None,
        transaction_id: str | None = None,
    ) -> dict[str, Any]: ...


class Database:
    def __init__(self, client: Client) -> None:
        self._client = client
        self._transaction_id: str | None = None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Save everything inside together. An inner one joins the outer."""
        if self._transaction_id is not None:
            yield
            return
        with self._client.transaction() as transaction_id:
            self._transaction_id = transaction_id
            try:
                yield
            finally:
                self._transaction_id = None

    @contextmanager
    def rehearsal(self) -> Iterator[None]:
        """Run everything inside for real, and then undo all of it."""
        try:
            with self.transaction():
                yield
                raise _Undo
        except _Undo:
            log_event(logger, "rehearsal_undone")

    def rows(self, sql: str, **values: object) -> list[dict[str, Any]]:
        """Return the rows of a query, or of a change that returns some."""
        answer = self._execute(
            f"WITH q AS ({sql}) SELECT to_jsonb(q)::text FROM q", values
        )
        return [
            json.loads(record[0]["stringValue"], parse_float=Decimal)
            for record in answer.get("records", [])
        ]

    def pages(
        self, sql: str, key: str, **values: object
    ) -> Iterator[dict[str, Any]]:
        """Read a long query in parts. The key must be unique in it."""
        after = None
        while True:
            page = self.rows(
                f"SELECT * FROM ({sql}) AS p"
                f" WHERE CAST(:after AS text) IS NULL"
                f' OR p.{key}::text COLLATE "C" > :after'
                f' ORDER BY p.{key}::text COLLATE "C" LIMIT {ROWS_PER_PAGE}',
                after=after,
                **values,
            )
            yield from page
            if len(page) < ROWS_PER_PAGE:
                return
            after = str(page[-1][key])

    def change(self, sql: str, **values: object) -> int:
        """Return how many rows were changed."""
        return self._execute(sql, values).get("numberOfRecordsUpdated", 0)

    def change_many(
        self, sql: str, items: Iterable[Mapping[str, object]]
    ) -> int:
        """Run a change that reads its rows from :items, in batches."""
        return sum(
            self.change(sql, items=to_json(batch))
            for batch in batched(items, ROWS_PER_WRITE)
        )

    def _execute(
        self, sql: str, values: Mapping[str, object]
    ) -> dict[str, Any]:
        began = monotonic()
        try:
            answer = self._send(sql, values)
        except Exception as error:
            # The location of the error is always this file, so name the
            # statement here.
            log_event(
                logger,
                "statement_failed",
                level=logging.WARNING,
                statement=_name(sql),
                reason_code=describe(error).code,
                milliseconds=round(1000 * (monotonic() - began)),
            )
            raise
        log_event(
            logger,
            "statement_done",
            level=logging.DEBUG,
            statement=_name(sql),
            rows=len(answer.get("records", []))
            or answer.get("numberOfRecordsUpdated", 0),
            milliseconds=round(1000 * (monotonic() - began)),
        )
        return answer

    def _send(self, sql: str, values: Mapping[str, object]) -> dict[str, Any]:
        return self._client.execute_statement(
            sql,
            parameters=[
                {
                    "name": name,
                    "value": (
                        {"isNull": True}
                        if value is None
                        else {"stringValue": str(value)}
                    ),
                }
                for name, value in values.items()
            ],
            transaction_id=self._transaction_id,
        )


class _Undo(Exception):
    pass


def _name(sql: str) -> str:
    """The first table of a statement. The values are never part of the SQL."""
    found = re.search(
        r"\b(INSERT INTO|UPDATE|FROM)\s+((?:ledger|source)\.\w+)", sql
    )
    if found is None:
        return "other"
    verb = {"INSERT INTO": "insert", "UPDATE": "update", "FROM": "read"}
    return f"{verb[found[1]]} {found[2]}"


def to_json(items: Iterable[Mapping[str, object]]) -> str:
    """Amounts and dates become text, so that no digit is lost."""
    return json.dumps(list(items), default=str)
