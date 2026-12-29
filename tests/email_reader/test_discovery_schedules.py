"""Check the discovery schedules without AWS."""

import json
import re
import runpy
from pathlib import Path

import pytest

from email_reader.file_processor.notification_processor import (
    notification_template,
)

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = runpy.run_path(
    str(ROOT / ".github/scripts/render-discovery-schedules.py")
)
CONFIG = SCRIPT["load"]()
EVENTS = CONFIG["events"]


def rendered():
    template = SCRIPT["TEMPLATE"].read_text("utf-8")
    text = SCRIPT["render"](template, CONFIG)
    # CloudFormation refuses a larger template that is not in S3.
    assert len(text.encode()) < 51_200
    found = re.findall(r"^  (\w+Schedule): (\{.*\})$", text, re.MULTILINE)
    schedules = {
        json.loads(body)["Properties"]["Name"]: json.loads(body)
        for _, body in found
    }
    # Each resource needs its own logical ID.
    assert len({logical_id for logical_id, _ in found}) == len(EVENTS)
    return schedules


def test_only_the_two_monthly_scans_are_enabled():
    enabled = {
        name: event
        for name, event in EVENTS.items()
        if event["state"] == "ENABLED"
    }
    monthly = {"schedule": "cron(0 2 1 * ? *)", "state": "ENABLED"}
    assert CONFIG["timezone"] == "Asia/Kolkata"
    assert enabled == {
        "ALL_STATEMENTS": {"has_attachment": True, **monthly},
        "ALL_ALERTS": {"has_attachment": False, **monthly},
    }


def test_each_event_becomes_one_schedule():
    schedules = rendered()
    assert list(schedules) == list(EVENTS)
    for name, event in EVENTS.items():
        properties = schedules[name]["Properties"]
        assert properties["State"] == event["state"]
        assert properties["ScheduleExpression"] == event["schedule"]
        assert properties["ScheduleExpressionTimezone"] == "Asia/Kolkata"
        expected = {
            "event_type": "EMAIL_DISCOVERY",
            "has_attachment": event["has_attachment"],
        }
        if "label" in event:
            expected["label"] = event["label"]
        assert json.loads(properties["Target"]["Input"]) == expected


def test_alert_events_use_labels_with_a_template():
    for name, event in EVENTS.items():
        if "label" in event and not event["has_attachment"]:
            assert notification_template(event["label"]), name


def test_pipeline_offers_every_event():
    workflow = ROOT / ".github/workflows/invoke-email-discovery.yml"
    options = re.findall(
        r"^          - (\w+)$", workflow.read_text("utf-8"), re.MULTILINE
    )
    assert options == list(EVENTS)


@pytest.mark.parametrize(
    "change",
    [
        {"state": "enabled"},
        {"has_attachment": "true"},
        {"label": " "},
        {"schedule": "daily"},
        {"extra": 1},
        # The same scan under a second name.
        {"label": None},
    ],
)
def test_invalid_settings_stop_the_deployment(tmp_path, change):
    base = {
        "has_attachment": True,
        "schedule": "rate(1 day)",
        "state": "DISABLED",
    }
    event = {**base, "label": "Example/Label", **change}
    if event["label"] is None:
        del event["label"]
    path = tmp_path / "schedules.json"
    events = {"ALL": base, "ONE": event}
    path.write_text(json.dumps({"timezone": "UTC", "events": events}))
    with pytest.raises(ValueError):
        SCRIPT["load"](path)


def test_a_repeated_name_stops_the_deployment(tmp_path):
    path = tmp_path / "schedules.json"
    path.write_text('{"timezone": "UTC", "events": {"A": {}, "A": {}}}')
    with pytest.raises(ValueError, match="twice"):
        SCRIPT["load"](path)
