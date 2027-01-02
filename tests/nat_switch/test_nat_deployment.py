"""Check deployment settings that must agree with the code."""

import json
import re
import runpy
from importlib import import_module
from pathlib import Path

import pytest

from nat_switch import lambda_handler, work
from nat_switch.network import OFF, ON

_ROOT = Path(__file__).resolve().parents[2]
_SCHEDULES = runpy.run_path(
    str(_ROOT / ".github/scripts/render-discovery-schedules.py")
)
_CONFIG = _SCHEDULES["load"]()
_EVENTS = _CONFIG["nat_events"]


def _read(name):
    return (_ROOT / "infra/cfn" / name).read_text("utf-8")


_TEMPLATE = _read("nat-switch-lambda.yml")
_NETWORK = _read("network.yml")


def _setting(name):
    (value,) = re.findall(rf"^\s+{name}: (.+)$", _TEMPLATE, re.MULTILINE)
    return value


def _times(schedule):
    """Return the minutes after midnight on the 25th."""
    minutes, hours = re.fullmatch(
        r"cron\(([\d,]+) ([\d-]+) 25 \* \? \*\)", schedule
    ).groups()
    first, _, last = hours.partition("-")
    return [
        hour * 60 + int(minute)
        for hour in range(int(first), int(last or first) + 1)
        for minute in minutes.split(",")
    ]


def test_the_handler_exists():
    module, function = _setting("Handler").rsplit(".", 1)
    assert callable(getattr(import_module(module), function))


def test_the_function_stays_outside_the_network():
    assert not re.search(r"^\s+VpcConfig:", _TEMPLATE, re.MULTILINE)


def test_the_network_reports_what_the_function_reads():
    assert f"- {ON}\n" in _NETWORK and f"- {OFF}\n" in _NETWORK
    assert _setting("NETWORK_STACK").endswith('-network"')
    nat = _NETWORK.split("\n  NatInstance:\n")[1].split("\n  PrivateRoute")[0]
    assert "CreationPolicy:" in nat and "--resource NatInstance" in nat
    outputs = _NETWORK.split("\nOutputs:\n")[1]
    for name in ("ActiveEgressMode", "PrivateRouteTableIds", "VpcId"):
        assert f"  {name}:\n" in outputs


def test_the_role_allows_every_size_and_name():
    sizes = _setting("INSTANCE_TYPES").split(",")
    allowed = re.search(r"ec2:InstanceType: \[(.+)\]", _TEMPLATE)[1]
    assert sizes == allowed.split(", ")
    for size in sizes:
        assert f"      - {size}\n" in _NETWORK
        # The image of the network template is not for ARM.
        assert not size.startswith("t4g")
    for name in re.findall(
        r'-(nat-instance|nat-instance-sg|public-a|private-rt-[ab])"', _TEMPLATE
    ):
        assert (
            f'Value: !Sub "${{ProjectName}}-${{EnvironmentName}}-{name}"'
            in (_NETWORK)
        )


def test_the_function_checks_every_queue_and_lambda_that_needs_the_nat():
    templates = {
        path.name.removesuffix("-lambda.yml")
        for path in (_ROOT / "infra/cfn").glob("*-lambda.yml")
        if "VpcConfig:" in path.read_text("utf-8")
        and path.name != "nat-switch-lambda.yml"
    }
    assert set(work.FUNCTIONS) == templates
    for name in work.FUNCTIONS:
        seconds = re.findall(
            r"^      Timeout: (\d+)$",
            _read(f"{name}-lambda.yml"),
            re.MULTILINE,
        )
        assert all(int(s) * 1000 < work._LONGEST_RUN_MS for s in seconds)


def test_the_nat_exists_only_around_the_monthly_work():
    assert {event["state"] for event in _EVENTS.values()} == {"ENABLED"}
    on, off, confirm = (
        _times(_EVENTS[name]["schedule"])
        for name in ("NAT_ON", "NAT_OFF", "NAT_CONFIRM_OFF")
    )
    scans = _times(_CONFIG["events"]["ALL_STATEMENTS"]["schedule"])
    ledger = _times(_CONFIG["ledger_events"]["LEDGER_RUN"]["schedule"])
    longest = int(_setting("Timeout")) // 60
    # A failed start leaves time for a second one before the scans.
    assert len(on) == 2
    assert max(on) + longest <= min(scans)
    assert max(ledger) + 60 <= min(off)
    assert max(off) + longest <= min(confirm)


def test_there_is_an_event_for_every_action():
    actions = [
        lambda_handler._read(_SCHEDULES["action_event"](event))
        for event in _EVENTS.values()
    ]
    assert sorted(actions) == sorted(
        (action, "schedule") for action in lambda_handler.ACTIONS
    )


def test_a_late_event_is_dropped():
    text = _SCHEDULES["render"](
        _SCHEDULES["TEMPLATE"].read_text("utf-8"), _CONFIG
    )
    found = dict(
        re.findall(r"^  (\w+)Schedule: (\{.*\})$", text, re.MULTILINE)
    )
    for name in ("NatOn", "NatOff", "NatConfirmOff"):
        target = json.loads(found[name])["Properties"]["Target"]
        assert target["EventBridgeParameters"]["DetailType"] == "NAT_SWITCH"
        assert target["RetryPolicy"] == {"MaximumEventAgeInSeconds": 600}
    assert "RetryPolicy" not in found["LedgerRun"]
    assert _setting("MaximumEventAgeInSeconds") == "600"
    assert _setting("MaximumRetryAttempts") == "0"


@pytest.mark.parametrize(
    "change",
    [
        {"NAT_OFF": {"state": "DISABLED"}},
        {"NAT_CONFIRM_OFF": {"state": "DISABLED"}},
        {"NAT_OFF": {"action": "on"}},
        {"NAT_OFF": {"action": "switch"}},
        {"NAT_OFF": {"schedule": "later"}},
    ],
)
def test_settings_that_could_leave_the_nat_on_stop_the_deployment(
    tmp_path, change
):
    events = {
        name: event | change.get(name, {}) for name, event in _EVENTS.items()
    }
    path = tmp_path / "schedules.json"
    path.write_text(json.dumps(_CONFIG | {"nat_events": events}))
    with pytest.raises(ValueError):
        _SCHEDULES["load"](path)


def test_every_reason_is_explained():
    """A reason is a fixed text in the code, or in the table of failures."""
    reasons = {"no_capacity"}
    for path in (_ROOT / "personal_finance/nat_switch").glob("*.py"):
        text = path.read_text("utf-8")
        reasons |= set(re.findall(r'SwitchError\("(\w+)"\)', text))
        reasons |= set(re.findall(r'return "(\w+_\w+)"', text))
        reasons |= set(re.findall(r'", "(\w+_\w+)"\),', text))
    guide = (_ROOT / "docs/monitoring.md").read_text("utf-8")
    section = guide.split("### NAT switch\n")[1].split("\n### ")[0]
    explained = set(re.findall(r"^\| `(\w+)`", section, re.MULTILINE))
    assert reasons == explained
