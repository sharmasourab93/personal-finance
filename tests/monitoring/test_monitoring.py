"""Check that the alarms watch what the code and the other templates use.

A wrong name does not fail a deployment. The alarm would only stay quiet.
"""

import json
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_TEMPLATE = (_ROOT / "infra/cfn/monitoring.yml").read_text("utf-8")
_PARAMETERS = json.loads(
    (_ROOT / "infra/params/monitoring.json").read_text("utf-8")
)
_SERVICES = ("email-reader", "book-keeper", "ledger", "nat-switch")
_PREFIX = "${ProjectName}-${EnvironmentName}-"


def _template(name):
    return (_ROOT / "infra/cfn" / name).read_text("utf-8")


def _resources():
    body = _TEMPLATE.split("\nResources:\n")[1].split("\nOutputs:")[0]
    parts = re.split(r"^  (\w+):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _alarms(namespace):
    return [
        text
        for text in _resources().values()
        if f"Namespace: {namespace}\n" in text
    ]


def _dimension(text):
    return re.search(r'Value: !Sub "([^"]+)"', text)[1]


def _dashboard():
    text = _resources()["Dashboard"].split("DashboardBody: !Sub |\n")[1]
    return json.loads(text)


def _values(name):
    rows = json.loads((_ROOT / "infra/params" / name).read_text("utf-8"))
    return {row["ParameterKey"]: row["ParameterValue"] for row in rows}


def _source(name):
    return (_ROOT / "personal_finance" / name).read_text("utf-8")


@pytest.mark.parametrize(
    ("alarm", "service", "threshold"),
    [
        ("EmailReaderFailures", "email-reader", 3),
        ("BookKeeperFailures", "book-keeper", 3),
        ("LedgerFailures", "ledger", 1),
        ("NatSwitchFailures", "nat-switch", 1),
    ],
)
def test_each_lambda_has_a_failure_alarm(alarm, service, threshold):
    text = _resources()[alarm]
    assert f"/aws/lambda/{_PREFIX}{service}" in text
    assert f"      Threshold: {threshold}\n" in text
    assert "GreaterThanOrEqualToThreshold" in text
    description = text.split("AlarmDescription: >-")[1]
    description = description.split("ScheduledQueryConfiguration")[0]
    # CloudWatch accepts at most 1,024 characters.
    assert len(" ".join(description.split())) <= 1024


def test_the_alarms_look_for_the_lines_that_the_code_writes():
    for name in ("email_reader", "book_keeper"):
        source = _source(f"{name}/lambda_handler.py")
        for field in ('"event": "failure"', '"reason"', '"item"', '"attempt"'):
            assert field in source
    source = _source("nat_switch/lambda_handler.py")
    for part in ('"failure"', "reason=", "item=", "attempt=1"):
        assert part in source
    assert '"ledger_stage_failed"' in _source("ledger/runner.py")
    assert '"ledger_start_failed"' in _source("ledger/lambda_handler.py")


def test_both_queues_give_up_when_the_alarm_rings():
    text = _template("email-reader-lambda.yml")
    assert re.findall(r"maxReceiveCount: (\d+)", text) == ["3"]
    assert _values("sqs-attachment-ingestion.json")["MaxReceiveCount"] == "3"


def test_a_crashed_document_is_free_again_before_the_next_attempt():
    timeout = int(
        _values("lambda-bookkeeper-statement.json")["TimeoutSeconds"]
    )
    (claim,) = re.findall(
        r"INTERVAL '(\d+) seconds'",
        _source("book_keeper/database_writer/aurora_writer.py"),
    )
    queue = _values("sqs-attachment-ingestion.json")
    retry = int(queue["QueueVisibilityTimeout"])
    assert timeout < int(claim) < retry
    # Three attempts end within ten minutes.
    assert 3 * retry <= 600


def test_the_alarms_watch_the_deployed_functions():
    # The queues try a failed run again, so their last failure is what counts.
    # The ledger and the NAT switch have no further attempt.
    names = [_dimension(text) for text in _alarms("AWS/Lambda")]
    assert names == [_PREFIX + "ledger", _PREFIX + "nat-switch"]
    for service in ("email-reader", "ledger", "nat-switch"):
        assert f'FunctionName: !Sub "{_PREFIX}{service}"' in _template(
            f"{service}-lambda.yml"
        )
    settings = json.loads(
        (_ROOT / "infra/params/lambda-bookkeeper-statement.json").read_text()
    )
    assert {
        "ParameterKey": "FunctionNameSuffix",
        "ParameterValue": "book-keeper",
    } in settings


def test_the_alarms_watch_the_deployed_queues():
    # The parameter file of the queue gives the queue its name.
    intake = "sqs-attachment-ingestion"
    assert (_ROOT / f"infra/params/{intake}.json").is_file()
    known = set(re.findall(r'QueueName: !Sub "([^"]+)"', _template("sqs.yml")))
    known = {name.replace("${ResourceName}", intake) for name in known}
    known |= set(
        re.findall(
            r'QueueName: !Sub "([^"]+)"', _template("email-reader-lambda.yml")
        )
    )
    watched = [_dimension(text) for text in _alarms("AWS/SQS")]
    assert set(watched) == known
    assert len(watched) == 5


def test_the_alarm_watches_the_schedule_group():
    (text,) = _alarms("AWS/Scheduler")
    assert f'Name: !Sub "{_dimension(text).split("}")[0]}' in _template(
        "eventbridge.yml"
    )
    assert _dimension(text) == _PREFIX + "schedules"


def test_the_standard_alarms_stay_in_the_free_tier():
    assert _TEMPLATE.count("      Namespace: AWS/") <= 10


def test_the_search_box_has_a_label_that_cloudwatch_accepts():
    for variable in _dashboard()["variables"]:
        # CloudWatch rejects the whole dashboard for a longer one.
        assert len(variable["label"]) <= 30


def test_the_dashboard_shows_every_alarm_and_every_log():
    widgets = _dashboard()["widgets"]
    (status,) = [w for w in widgets if w["type"] == "alarm"]
    assert sorted(status["properties"]["alarms"]) == sorted(
        f"${{{name}.Arn}}"
        for name, text in _resources().items()
        if re.search(r"AWS::CloudWatch::(Log)?Alarm", text)
    )
    logs = [w["properties"]["query"] for w in widgets if w["type"] == "log"]
    assert logs
    for query in logs:
        for service in _SERVICES:
            assert f"SOURCE '/aws/lambda/{_PREFIX}{service}'" in query


def test_the_parameter_file_matches_the_template():
    names = re.findall(
        r"^  (\w+):$",
        _TEMPLATE.split("\nParameters:\n")[1].split("\nResources:")[0],
        re.MULTILINE,
    )
    assert [entry["ParameterKey"] for entry in _PARAMETERS] == names


def test_the_queues_leave_room_within_the_limit_of_the_account():
    # Ten runs at once, of which discovery, the stream and the ledger need some.
    limits = [
        int(value)
        for name in ("email-reader-lambda.yml", "book-keeper-lambda.yml")
        for value in re.findall(r"MaximumConcurrency: (\d+)", _template(name))
    ]
    assert len(limits) == 2 and sum(limits) <= 7
