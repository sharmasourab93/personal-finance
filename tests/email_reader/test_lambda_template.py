"""Check template settings that AWS validates only during deployment."""

import re
from pathlib import Path

_TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "infra"
    / "cfn"
    / "email-reader-lambda.yml"
)


def _seconds(name):
    values = re.findall(
        rf"^\s+{name}: (\d+)$", _TEMPLATE.read_text("utf-8"), re.MULTILINE
    )
    assert len(values) == 1
    return int(values[0])


def test_queue_hides_a_task_for_longer_than_the_function_can_run():
    # Lambda rejects the queue mapping otherwise.
    assert _seconds("VisibilityTimeout") > _seconds("Timeout")
