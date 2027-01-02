"""Check every state of the network, and everything that can fail."""

import json
import logging
from types import SimpleNamespace

import pytest
from botocore.exceptions import EndpointConnectionError

from fake_aws import NO_ROOM, OFF, ON, STACK, TABLES, FakeAws, client_error
from nat_switch import lambda_handler, work
from nat_switch.lambda_handler import NatSwitchFailed, handler

RUN = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def start(monkeypatch):
    """Run the handler against a fake AWS account."""
    monkeypatch.setenv("NETWORK_STACK", STACK)
    monkeypatch.setenv("RESOURCE_PREFIX", "example")
    monkeypatch.setenv("INSTANCE_TYPES", "t3a.nano,t3.micro")

    def run(aws, action, **event):
        monkeypatch.setattr(lambda_handler.boto3, "client", aws.client)
        monkeypatch.setattr(lambda_handler.time, "sleep", aws.sleep)
        context = SimpleNamespace(
            get_remaining_time_in_millis=lambda: aws.seconds_left() * 1000
        )
        return handler({"action": action, **event}, context)

    return run


def reason_of(start, aws, action):
    with pytest.raises(NatSwitchFailed) as error:
        start(aws, action)
    return str(error.value).split(": ")[1]


# Turning on


def test_on_creates_the_nat_and_keeps_every_other_setting(start):
    aws = FakeAws()
    answer = start(aws, "on")
    assert answer == {"state": "on", "changed": True, "waiting_for": None}
    assert aws.requests == [
        {
            "VpcCidr": "previous",
            "EgressMode": ON,
            "NatInstanceType": "t3a.nano",
        }
    ]


def test_on_twice_changes_nothing_the_second_time(start):
    aws = FakeAws()
    start(aws, "on")
    assert start(aws, "on")["changed"] is False
    assert len(aws.requests) == 1


def test_on_uses_the_second_size_when_the_first_has_no_room(start):
    aws = FakeAws()
    aws.outcomes = [NO_ROOM, None]
    assert start(aws, "on")["state"] == "on"
    sizes = [request["NatInstanceType"] for request in aws.requests]
    assert sizes == ["t3a.nano", "t3.micro"]


@pytest.mark.parametrize(
    ("failure", "reason", "attempts"),
    [
        (NO_ROOM, "no_capacity", 2),
        ("(Error Code: InsufficientInstanceCapacity)", "no_capacity", 2),
        ("Received 1 FAILURE signal(s) out of 1", "nat_setup_failed", 1),
        ("Failed to receive 1 resource signal(s)", "nat_setup_failed", 1),
        ("You are not authorized to perform this", "access_denied", 1),
        ("Insufficient permissions", "stack_update_failed", 1),
        ("VcpuLimitExceeded", "account_limit_reached", 1),
        ("example-sg already exists", "old_part_in_the_way", 1),
        ("Something new", "stack_update_failed", 1),
    ],
)
def test_on_reports_why_cloudformation_undid_the_change(
    start, failure, reason, attempts
):
    aws = FakeAws()
    aws.outcomes = [failure, failure]
    assert reason_of(start, aws, "on") == reason
    assert len(aws.requests) == attempts


@pytest.mark.parametrize("state", ["stopped", "stopping"])
def test_on_starts_a_nat_that_a_person_stopped(start, state):
    aws = FakeAws(ON)
    aws.instances["i-example1"]["state"] = state
    assert start(aws, "on")["changed"] is True
    assert aws.calls.count("start_instances") == 1
    assert aws.requests == []


def test_on_starts_a_broken_nat_only_once(start):
    aws = FakeAws(ON)
    nat = aws.instances["i-example1"]
    nat["state"] = "stopped"
    aws.start_instances = lambda InstanceIds: nat.update(state="stopping")
    assert reason_of(start, aws, "on") == "nat_unhealthy"
    assert aws.calls.count("start_instances") == 1


def test_on_refuses_a_nat_that_does_not_work(start):
    aws = FakeAws(ON)
    aws.instances["i-example1"]["health"] = "impaired"
    assert reason_of(start, aws, "on") == "nat_unhealthy"


@pytest.mark.parametrize(
    "instances", [{}, {"i-example1": {"state": "terminated"}}]
)
def test_on_reports_a_nat_that_a_person_deleted(start, instances):
    aws = FakeAws(ON)
    aws.instances = instances
    assert reason_of(start, aws, "on") == "nat_instance_missing"


@pytest.mark.parametrize(
    "route", [None, {"InstanceId": "i-other", "State": "active"}]
)
def test_on_checks_the_route_of_both_subnets(start, route):
    aws = FakeAws(ON)
    del aws.routes[TABLES[1]]
    if route:
        aws.routes[TABLES[1]] = route
    assert reason_of(start, aws, "on") == "nat_route_missing"


def test_on_first_removes_dead_routes(start):
    aws = FakeAws()
    aws.routes = {TABLES[0]: {"State": "blackhole"}}
    assert start(aws, "on")["state"] == "on"
    assert aws.calls.index("delete_route") < aws.calls.index("update_stack")


def test_on_never_touches_a_route_that_works(start):
    aws = FakeAws()
    aws.routes = {TABLES[0]: {"GatewayId": "other", "State": "active"}}
    assert reason_of(start, aws, "on") == "default_route_in_use"
    assert "delete_route" not in aws.calls and aws.requests == []


# Turning off


def test_off_deletes_the_nat(start):
    aws = FakeAws(ON)
    answer = start(aws, "off")
    assert answer == {"state": "off", "changed": True, "waiting_for": None}
    assert aws.instances == {} and aws.routes == {}
    assert start(aws, "off")["changed"] is False
    assert len(aws.requests) == 1


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("queue", work.QUEUES)
def test_off_waits_for_messages(start, queue, position):
    aws = FakeAws(ON)
    aws.queues[f"example-{queue}"][position] = 1
    answer = start(aws, "off")
    assert answer == {"state": "on", "changed": False, "waiting_for": queue}
    assert aws.requests == []


@pytest.mark.parametrize("name", work.FUNCTIONS)
def test_off_waits_for_a_running_lambda(start, name):
    aws = FakeAws(ON)
    group = f"/aws/lambda/example-{name}"
    aws.logs[group] = [f"START RequestId: {RUN} Version: $LATEST"]
    assert start(aws, "off")["waiting_for"] == name
    # The same line also ends a crash or a timeout.
    aws.logs[group].append(f"REPORT RequestId: {RUN}\tStatus: timeout")
    assert start(aws, "off")["state"] == "off"


def test_off_sees_work_that_was_between_two_steps(start):
    aws = FakeAws(ON)
    queue = aws.queues["example-sqs-attachment-ingestion"]
    wait = aws.sleep

    def sleep(seconds):
        queue[0] = 1
        wait(seconds)

    aws.sleep = sleep
    assert start(aws, "off")["waiting_for"] == "sqs-attachment-ingestion"


def test_off_keeps_the_nat_when_the_work_cannot_be_checked(start):
    aws = FakeAws(ON)
    aws.errors["get_queue_attributes"] = client_error("AccessDenied")
    assert reason_of(start, aws, "off") == "access_denied"
    assert aws.requests == []


def test_off_reports_an_update_that_failed(start):
    aws = FakeAws(ON)
    aws.outcomes = ["Something new"]
    assert reason_of(start, aws, "off") == "stack_update_failed"


def test_off_reports_a_nat_that_cloudformation_left_behind(start):
    aws = FakeAws(ON)
    aws.stays_behind = True
    assert reason_of(start, aws, "off") == "nat_instance_left"
    for action in ("on", "off", "confirm off"):
        assert reason_of(start, aws, action) == "nat_instance_left"


def test_confirm_off_reports_a_nat_that_still_runs(start):
    assert reason_of(start, FakeAws(ON), "confirm off") == "nat_still_on"
    assert start(FakeAws(), "confirm off")["state"] == "off"


# Both


@pytest.mark.parametrize(("mode", "action"), [(OFF, "on"), (ON, "off")])
def test_an_update_of_someone_else_is_finished_first(start, mode, action):
    aws = FakeAws(mode)
    aws.status, aws.updating = "UPDATE_IN_PROGRESS", 2
    # The outputs can be missing until the update ends.
    aws.has_output = False

    def finish():
        aws.status, aws.has_output = "UPDATE_COMPLETE", True

    aws._finish, original = finish, aws._finish
    wait = aws.sleep

    def sleep(seconds):
        wait(seconds)
        if not aws.updating:
            aws._finish = original

    aws.sleep = sleep
    assert start(aws, action)["state"] == action


def test_an_update_that_starts_a_moment_earlier_is_not_an_error(start):
    aws = FakeAws()
    aws.busy_answers = 2
    assert start(aws, "on")["state"] == "on"
    assert len(aws.requests) == 1


@pytest.mark.parametrize("action", ["on", "off", "confirm off"])
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"exists": False}, "stack_missing"),
        ({"status": "UPDATE_ROLLBACK_FAILED"}, "stack_needs_repair"),
        ({"status": "ROLLBACK_COMPLETE"}, "stack_needs_repair"),
        ({"has_output": False}, "network_template_outdated"),
        ({"mode": "NatGatewaySingle"}, "other_egress_mode"),
        ({"status": "UPDATE_IN_PROGRESS"}, "out_of_time"),
    ],
)
def test_a_stack_that_cannot_be_switched_is_not_touched(
    start, action, change, reason
):
    aws = FakeAws()
    vars(aws).update(change)
    assert reason_of(start, aws, action) == reason
    assert aws.requests == []
    assert aws.seconds_left() > 0


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (client_error("AccessDenied"), "access_denied"),
        (client_error("Throttling"), "aws_unavailable"),
        (client_error("ValidationError"), "aws_request_failed"),
        (EndpointConnectionError(endpoint_url="x"), "aws_unavailable"),
        (KeyError("secret-name"), "unexpected_error"),
    ],
)
def test_a_failed_request_has_a_fixed_reason(start, caplog, error, reason):
    aws = FakeAws()
    aws.errors["describe_stacks"] = error
    with caplog.at_level(logging.INFO):
        assert reason_of(start, aws, "on") == reason
    line = json.loads(caplog.records[-1].message)
    assert line["event"] == "failure"
    assert (line["reason"], line["item"], line["attempt"]) == (
        reason,
        "nat on",
        1,
    )
    assert "made up" not in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize(
    "event",
    [
        None,
        {},
        {"action": "switch"},
        {"action": ["on"]},
        {"action": "on", "started_by": "someone"},
        {"action": "on", "extra": 1},
    ],
)
def test_an_unknown_event_changes_nothing(monkeypatch, event):
    def refuse(*args, **kwargs):
        raise AssertionError("AWS was called")

    monkeypatch.setattr(lambda_handler.boto3, "client", refuse)
    with pytest.raises(NatSwitchFailed, match="unknown: invalid_event"):
        handler(event, None)


def test_a_postponed_switch_is_not_logged_as_finished(start, caplog):
    aws = FakeAws(ON)
    aws.queues["example-email-reader-extraction"][0] = 1
    with caplog.at_level(logging.INFO):
        start(aws, "off", started_by="schedule")
    events = [json.loads(record.message)["event"] for record in caplog.records]
    assert events == ["nat_switch_requested", "nat_off_postponed"]
