"""Check deployment settings that must agree with the code."""

import json
import re
import runpy
from importlib import import_module
from pathlib import Path

from ledger import lambda_handler
from ledger.storage import run_log

_ROOT = Path(__file__).resolve().parents[2]
_TEMPLATE = (_ROOT / "infra/cfn/ledger-lambda.yml").read_text("utf-8")
_SCHEDULES = runpy.run_path(
    str(_ROOT / ".github/scripts/render-discovery-schedules.py")
)
_EVENTS = _SCHEDULES["load"]()["ledger_events"]


def _setting(name):
    values = re.findall(rf"^\s+{name}: (.+)$", _TEMPLATE, re.MULTILINE)
    assert len(values) == 1
    return values[0]


def test_the_handler_exists():
    module, function = _setting("Handler").rsplit(".", 1)
    assert callable(getattr(import_module(module), function))


def test_a_run_stays_locked_for_longer_than_the_function_can_run():
    minutes = int(re.search(r"interval '(\d+) minutes'", run_log._UNTIL)[1])
    assert int(_setting("Timeout")) < minutes * 60


def test_the_job_runs_in_the_private_subnets():
    block = _TEMPLATE.split("VpcConfig:")[1].split("Tags:")[0]
    assert "-private-subnet-ids" in block
    assert "-workload-sg-id" in block
    # Without it, Lambda cannot create its network interfaces.
    assert "AWSLambdaVPCAccessExecutionRole" in _TEMPLATE


def test_only_the_monthly_run_starts_by_itself():
    enabled = {
        name: event["schedule"]
        for name, event in _EVENTS.items()
        if event["state"] == "ENABLED"
    }
    # The email scans start at 02:00 on the same day.
    assert enabled == {"LEDGER_RUN": "cron(45 2 25 * ? *)"}
    assert _setting("MaximumRetryAttempts") == "0"


def test_there_is_an_event_for_every_action_that_the_job_accepts():
    actions = [
        lambda_handler._read(_SCHEDULES["ledger_event"](event))
        for event in _EVENTS.values()
    ]
    assert sorted(actions) == sorted(
        (action, "schedule") for action in lambda_handler.ACTIONS
    )


def test_the_job_has_its_own_dependencies():
    text = (_ROOT / "personal_finance/ledger/requirements.txt").read_text()
    assert [re.split("[<>=]", line)[0] for line in text.split()] == ["boto3"]


def test_the_connection_has_every_field():
    block = _TEMPLATE.split("AURORA_CONNECTION:")[1].split("Tags:")[0]
    text = "x".join(re.findall(r"- '(.+)'", block))
    assert set(json.loads(text)) == {
        "region",
        "cluster_arn",
        "database_name",
        "secret_arn",
    }
