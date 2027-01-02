"""Print the EventBridge template with one schedule for each event.

CloudFormation cannot read a list of schedules from a parameter file, so the
deployment renders them. JSON is valid YAML, so each schedule is one line.
"""

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "infra/cfn/eventbridge.yml"
SCHEDULES = ROOT / "infra/params/email-discovery-schedules.json"
MARKER = "  # DISCOVERY_SCHEDULES\n"

_REQUIRED = {"has_attachment", "schedule", "state"}
_LEDGER_ACTIONS = ("run", "check", "open records", "abandon")
_NAT_ACTIONS = ("on", "off", "confirm off")


def _reject_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Refuse a repeated name, which JSON would otherwise drop silently."""
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("A name appears twice in the schedule file")
    return values


def load(path: Path = SCHEDULES) -> dict[str, Any]:
    """Read the schedule file and refuse anything unexpected."""
    config = json.loads(
        path.read_text("utf-8"), object_pairs_hook=_reject_repeats
    )
    if (
        set(config) != {"timezone", "events", "ledger_events", "nat_events"}
        or not config["events"]
    ):
        raise ValueError("Expected a timezone and three groups of events")
    seen: dict[tuple[str | None, bool], str] = {}
    for name, event in config["events"].items():
        if not _REQUIRED <= set(event) <= _REQUIRED | {"label"}:
            raise ValueError(f"{name}: unexpected or missing settings")
        label = event.get("label")
        if "label" in event and (
            not isinstance(label, str) or not label or label != label.strip()
        ):
            raise ValueError(f"{name}: invalid label")
        if not isinstance(event["has_attachment"], bool):
            raise ValueError(f"{name}: has_attachment must be true or false")
        _check_schedule(name, event)
        selection = (label, event["has_attachment"])
        if selection in seen:
            raise ValueError(f"{name} repeats {seen[selection]}")
        seen[selection] = name
    names = [
        name
        for group in ("events", "ledger_events", "nat_events")
        for name in config[group]
    ]
    if len(set(names)) != len(names):
        raise ValueError("Two events have the same name")
    _check_actions(config, "ledger_events", _LEDGER_ACTIONS)
    for name, event in config["ledger_events"].items():
        # The others exist so that a person can start them by hand.
        if event["action"] != "run" and event["state"] == "ENABLED":
            raise ValueError(f"{name}: only a run can have a schedule")
    _check_actions(config, "nat_events", _NAT_ACTIONS)
    _check_nat_goes_off(config["nat_events"])
    return config


def _check_schedule(name: str, event: dict[str, Any]) -> None:
    """Check what every kind of event has."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name):
        raise ValueError(f"Invalid event name: {name}")
    if event["state"] not in ("ENABLED", "DISABLED"):
        raise ValueError(f"{name}: state must be ENABLED or DISABLED")
    if not re.fullmatch(r"(cron|rate)\([^()]+\)", str(event["schedule"])):
        raise ValueError(f"{name}: schedule must be cron(...) or rate(...)")


def _check_actions(
    config: dict[str, Any], group: str, known: tuple[str, ...]
) -> None:
    """Check the events that start a job with an action."""
    actions = []
    for name, event in config[group].items():
        if set(event) != {"action", "schedule", "state"}:
            raise ValueError(f"{name}: unexpected or missing settings")
        _check_schedule(name, event)
        if event["action"] not in known:
            raise ValueError(f"{name}: unknown action")
        actions.append(event["action"])
    if len(set(actions)) != len(actions):
        raise ValueError(f"{group}: an action appears twice")


def _check_nat_goes_off(events: dict[str, Any]) -> None:
    """A NAT that starts by itself must also stop by itself."""
    enabled = {
        event["action"]
        for event in events.values()
        if event["state"] == "ENABLED"
    }
    if "on" in enabled and enabled != set(_NAT_ACTIONS):
        raise ValueError("NAT: enable off and confirm off together with on")


def discovery_event(event: dict[str, Any]) -> dict[str, Any]:
    """Build the event the Email Reader receives."""
    detail: dict[str, Any] = {"event_type": "EMAIL_DISCOVERY"}
    # Without a label, discovery scans every eligible label.
    if "label" in event:
        detail["label"] = event["label"]
    detail["has_attachment"] = event["has_attachment"]
    return detail


def action_event(event: dict[str, Any]) -> dict[str, Any]:
    """Build the event that the ledger job or the NAT switch receives."""
    return {"action": event["action"], "started_by": "schedule"}


def _schedule(
    name: str,
    event: dict[str, Any],
    timezone: str,
    detail_type: str,
    detail: dict[str, Any],
) -> dict:
    """Build one schedule that publishes its event to the bus."""
    # A late event could create a NAT that nothing deletes again.
    retry = {"RetryPolicy": {"MaximumEventAgeInSeconds": 600}}
    return {
        "Type": "AWS::Scheduler::Schedule",
        "Properties": {
            "Name": name,
            "GroupName": {"Ref": "ScheduleGroup"},
            "ScheduleExpression": event["schedule"],
            "ScheduleExpressionTimezone": timezone,
            "State": event["state"],
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "Target": {
                "Arn": {"Fn::GetAtt": ["EventBus", "Arn"]},
                "RoleArn": {"Fn::GetAtt": ["ScheduleExecutionRole", "Arn"]},
                "EventBridgeParameters": {
                    "Source": {
                        "Fn::Sub": "${ProjectName}.${EnvironmentName}.scheduler"
                    },
                    "DetailType": detail_type,
                },
                "Input": json.dumps(detail),
                **(retry if detail_type == "NAT_SWITCH" else {}),
            },
        },
    }


def render(template: str, config: dict[str, Any]) -> str:
    """Replace the marker with the configured schedules."""
    if template.count(MARKER) != 1:
        raise ValueError("The template needs exactly one schedule marker")
    timezone = config["timezone"]
    schedules = {
        name: _schedule(
            name, event, timezone, "EMAIL_DISCOVERY", discovery_event(event)
        )
        for name, event in config["events"].items()
    } | {
        name: _schedule(
            name, event, timezone, detail_type, action_event(event)
        )
        for group, detail_type in (
            ("ledger_events", "LEDGER_JOB"),
            ("nat_events", "NAT_SWITCH"),
        )
        for name, event in config[group].items()
    }
    lines = [
        f"  {name.title().replace('_', '')}Schedule: {json.dumps(body)}\n"
        for name, body in schedules.items()
    ]
    return template.replace(MARKER, "".join(lines))


if __name__ == "__main__":
    sys.stdout.write(render(TEMPLATE.read_text("utf-8"), load()))
