"""Find work that still needs the NAT."""

import re
import time
from collections.abc import Callable
from typing import Any

QUEUES = ("email-reader-extraction", "sqs-attachment-ingestion")
FUNCTIONS = ("email-reader", "book-keeper", "ledger")
_COUNTS = (
    "ApproximateNumberOfMessages",
    "ApproximateNumberOfMessagesNotVisible",
    "ApproximateNumberOfMessagesDelayed",
)
# Lambda writes one line when a run starts, and one when it ends, crashes or
# times out. No function runs for longer than 15 minutes.
_LINE = re.compile(r"(START|REPORT) RequestId: ([0-9a-f-]{36})")
_LONGEST_RUN_MS = 16 * 60 * 1000


class RunningWork:
    def __init__(
        self,
        sqs: Any,
        logs: Any,
        prefix: str,
        *,
        wait: Callable[[float], None],
    ) -> None:
        self._sqs = sqs
        self._logs = logs
        self._prefix = prefix
        self._wait = wait

    def find(self) -> str | None:
        """Return the first queue or Lambda that is busy.

        Look twice. An email or a file between two steps is in no queue for a
        moment, and the counts of SQS can be a minute old.
        """
        busy = self._look()
        if busy is None:
            self._wait(60)
            busy = self._look()
        return busy

    def _look(self) -> str | None:
        for name in QUEUES:
            if self._has_messages(name):
                return name
        for name in FUNCTIONS:
            if self._is_running(name):
                return name
        return None

    def _has_messages(self, name: str) -> bool:
        url = self._sqs.get_queue_url(QueueName=f"{self._prefix}-{name}")[
            "QueueUrl"
        ]
        counts = self._sqs.get_queue_attributes(
            QueueUrl=url, AttributeNames=list(_COUNTS)
        )["Attributes"]
        return any(int(counts[count]) for count in _COUNTS)

    def _is_running(self, name: str) -> bool:
        pages = self._logs.get_paginator("filter_log_events").paginate(
            logGroupName=f"/aws/lambda/{self._prefix}-{name}",
            startTime=int(time.time() * 1000) - _LONGEST_RUN_MS,
            filterPattern='?"START RequestId" ?"REPORT RequestId"',
        )
        runs: dict[str, set[str]] = {"START": set(), "REPORT": set()}
        for page in pages:
            for event in page["events"]:
                line = _LINE.match(event["message"])
                if line:
                    runs[line[1]].add(line[2])
        return bool(runs["START"] - runs["REPORT"])
