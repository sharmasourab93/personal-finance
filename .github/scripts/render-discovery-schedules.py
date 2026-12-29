"""Print the EventBridge template with one schedule for each discovery event.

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
    if set(config) != {"timezone", "events"} or not config["events"]:
        raise ValueError("Expected a timezone and at least one event")
    seen: dict[tuple[str | None, bool], str] = {}
    for name, event in config["events"].items():
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name):
            raise ValueError(f"Invalid event name: {name}")
        if not _REQUIRED <= set(event) <= _REQUIRED | {"label"}:
            raise ValueError(f"{name}: unexpected or missing settings")
        label = event.get("label")
        if "label" in event and (
            not isinstance(label, str) or not label or label != label.strip()
        ):
            raise ValueError(f"{name}: invalid label")
        if not isinstance(event["has_attachment"], bool):
            raise ValueError(f"{name}: has_attachment must be true or false")
        if event["state"] not in ("ENABLED", "DISABLED"):
            raise ValueError(f"{name}: state must be ENABLED or DISABLED")
        if not re.fullmatch(r"(cron|rate)\([^()]+\)", str(event["schedule"])):
            raise ValueError(
                f"{name}: schedule must be cron(...) or rate(...)"
            )
        selection = (label, event["has_attachment"])
        if selection in seen:
            raise ValueError(f"{name} repeats {seen[selection]}")
        seen[selection] = name
    return config


def discovery_event(event: dict[str, Any]) -> dict[str, Any]:
    """Build the event the Email Reader receives."""
    detail: dict[str, Any] = {"event_type": "EMAIL_DISCOVERY"}
    # Without a label, discovery scans every eligible label.
    if "label" in event:
        detail["label"] = event["label"]
    detail["has_attachment"] = event["has_attachment"]
    return detail


def _schedule(name: str, event: dict[str, Any], timezone: str) -> dict:
    """Build one schedule that publishes its event to the bus."""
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
                    "DetailType": "EMAIL_DISCOVERY",
                },
                "Input": json.dumps(discovery_event(event)),
            },
        },
    }


def render(template: str, config: dict[str, Any]) -> str:
    """Replace the marker with the configured schedules."""
    if template.count(MARKER) != 1:
        raise ValueError("The template needs exactly one schedule marker")
    lines = [
        f"  {name.title().replace('_', '')}Schedule: "
        + json.dumps(_schedule(name, event, config["timezone"]))
        + "\n"
        for name, event in config["events"].items()
    ]
    return template.replace(MARKER, "".join(lines))


if __name__ == "__main__":
    sys.stdout.write(render(TEMPLATE.read_text("utf-8"), load()))
