"""Create or delete the NAT instance, depending on what exists now."""

import json
import logging
import os
import time
from pathlib import Path
from traceback import extract_tb
from typing import Any

import boto3
from botocore.config import Config

from nat_switch.errors import SwitchError, describe
from nat_switch.network import Network
from nat_switch.switch import Clock, NatSwitch, Result
from nat_switch.work import RunningWork

logger = logging.getLogger("nat_switch")
# Lambda shows only warnings by default.
logger.setLevel(logging.INFO)

#   on           create the NAT, or start it again if it was stopped
#   off          delete the NAT, unless work still needs it
#   confirm off  fail if the NAT still exists
ACTIONS = ("on", "off", "confirm off")


class NatSwitchFailed(RuntimeError):
    """The text holds only the action and a fixed reason."""


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    action = "unknown"
    try:
        action, started_by = _read(event)
        _log("nat_switch_requested", action=action, started_by=started_by)
        result = _run(_build(context), action)
    except Exception as error:
        reason = describe(error)
        # The text of an AWS error can hold identifiers, so leave it out.
        _log(
            "failure",
            level=logging.ERROR,
            reason=reason,
            item=f"nat {action}",
            attempt=1,
            error=type(error).__name__,
            where=_where(error),
        )
        raise NatSwitchFailed(f"{action}: {reason}") from None
    answer = {
        "state": result.state,
        "changed": result.changed,
        "waiting_for": result.waiting_for,
    }
    _log(
        "nat_off_postponed" if result.waiting_for else "nat_switch_finished",
        action=action,
        **answer,
    )
    return answer


def _read(event: object) -> tuple[str, str]:
    """Refuse anything unknown. There is no default, because one could be wrong."""
    if not isinstance(event, dict) or event.keys() - {"action", "started_by"}:
        raise SwitchError("invalid_event")
    action = event.get("action")
    started_by = event.get("started_by", "person")
    if action not in ACTIONS or started_by not in ("person", "schedule"):
        raise SwitchError("invalid_event")
    return action, started_by


def _build(context: Any) -> NatSwitch:
    config = Config(
        connect_timeout=5,
        read_timeout=20,
        retries={"mode": "standard", "total_max_attempts": 5},
    )
    clock = Clock(
        lambda: context.get_remaining_time_in_millis() / 1000, time.sleep
    )
    return NatSwitch(
        Network(
            boto3.client("cloudformation", config=config),
            boto3.client("ec2", config=config),
            os.environ["NETWORK_STACK"],
        ),
        RunningWork(
            boto3.client("sqs", config=config),
            boto3.client("logs", config=config),
            os.environ["RESOURCE_PREFIX"],
            wait=clock.wait,
        ),
        tuple(os.environ["INSTANCE_TYPES"].split(",")),
        clock,
    )


def _run(switch: NatSwitch, action: str) -> Result:
    if action == "on":
        return switch.turn_on()
    if action == "off":
        return switch.turn_off()
    return switch.confirm_off()


def _where(error: Exception) -> str:
    frame = extract_tb(error.__traceback__)[-1]
    return f"{Path(frame.filename).name}:{frame.lineno}"


def _log(event: str, *, level: int = logging.INFO, **fields: object) -> None:
    logger.log(level, json.dumps({"event": event, **fields}))
