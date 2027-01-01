"""Every AWS request about the network stack, its NAT instance and its routes."""

import re
from dataclasses import dataclass
from typing import Any

from botocore.exceptions import ClientError

from nat_switch.errors import SwitchError

ON = "NatInstanceSingle"
OFF = "None"
_ANYWHERE = "0.0.0.0/0"
_FULL = "no_capacity"
# CloudFormation accepts an update only in these states.
_READY = {
    "CREATE_COMPLETE",
    "IMPORT_COMPLETE",
    "IMPORT_ROLLBACK_COMPLETE",
    "UPDATE_COMPLETE",
    "UPDATE_ROLLBACK_COMPLETE",
}
# What a failure text of CloudFormation contains, and its reason. The first
# match counts.
_FAILURES = (
    (r"insufficientinstancecapacity|not have sufficient .*capacity", _FULL),
    (r"requested configuration is currently not supported", _FULL),
    (r"instance type .*not supported in .*availability zone", _FULL),
    (r"signal", "nat_setup_failed"),
    (r"limit ?exceeded", "account_limit_reached"),
    (r"not authorized|access ?denied|unauthorizedoperation", "access_denied"),
    (r"already exists|duplicate", "old_part_in_the_way"),
)


class StackBusy(RuntimeError):
    """Another update started first."""


@dataclass(frozen=True)
class Stack:
    status: str
    parameters: tuple[str, ...]
    mode: str
    route_tables: tuple[str, ...]

    @property
    def is_changing(self) -> bool:
        return self.status.endswith("_IN_PROGRESS")

    @property
    def is_on(self) -> bool:
        return self.mode == ON


@dataclass(frozen=True)
class Instance:
    id: str
    state: str
    health: str


class Network:
    def __init__(self, cloudformation: Any, ec2: Any, stack_name: str) -> None:
        self._cloudformation = cloudformation
        self._ec2 = ec2
        self._name = stack_name

    def stack(self) -> Stack:
        """Read the state. Refuse a stack that this module cannot switch."""
        try:
            (found,) = self._cloudformation.describe_stacks(
                StackName=self._name
            )["Stacks"]
        except ClientError as error:
            if "does not exist" in str(error):
                raise SwitchError("stack_missing") from None
            raise
        status = found["StackStatus"]
        parameters = tuple(
            item["ParameterKey"] for item in found.get("Parameters", ())
        )
        outputs = {
            item["OutputKey"]: item["OutputValue"]
            for item in found.get("Outputs", ())
        }
        stack = Stack(
            status=status,
            parameters=parameters,
            mode=outputs.get("ActiveEgressMode", ""),
            route_tables=tuple(
                outputs.get("PrivateRouteTableIds", "").split(",")
            ),
        )
        # The outputs are complete only after an update.
        if stack.is_changing:
            return stack
        if status not in _READY:
            raise SwitchError("stack_needs_repair")
        # This output came together with the signal that the NAT works. Without
        # both, a NAT that forwards nothing would look fine.
        if not stack.mode:
            raise SwitchError("network_template_outdated")
        if stack.mode not in (ON, OFF):
            raise SwitchError("other_egress_mode")
        return stack

    def request(
        self, stack: Stack, mode: str, instance_type: str | None
    ) -> None:
        """Ask for another mode. The template and all other settings stay."""
        changes = {"EgressMode": mode}
        if instance_type is not None:
            changes["NatInstanceType"] = instance_type
        try:
            self._cloudformation.update_stack(
                StackName=self._name,
                UsePreviousTemplate=True,
                Parameters=[
                    (
                        {"ParameterKey": name, "ParameterValue": changes[name]}
                        if name in changes
                        else {"ParameterKey": name, "UsePreviousValue": True}
                    )
                    for name in stack.parameters
                ],
            )
        except ClientError as error:
            text = str(error)
            if "_IN_PROGRESS" in text:
                raise StackBusy from None
            # Another start was faster, so there is nothing left to change.
            if "No updates are to be performed" not in text:
                raise

    def failure(self) -> str:
        """Return the reason of the last update that was undone."""
        first = ""
        pages = self._cloudformation.get_paginator(
            "describe_stack_events"
        ).paginate(StackName=self._name)
        # The newest event comes first, so the last one found is the cause.
        for page in pages:
            for event in page["StackEvents"]:
                status = event.get("ResourceStatus", "")
                is_stack = event.get("PhysicalResourceId") == event["StackId"]
                if is_stack and status == "UPDATE_IN_PROGRESS":
                    return _reason(first)
                if status.endswith("_FAILED"):
                    first = event.get("ResourceStatusReason", "")
        return _reason(first)

    def instance(self) -> Instance | None:
        """Find the NAT of the stack. None if it was deleted by hand."""
        detail = self._cloudformation.describe_stack_resource(
            StackName=self._name, LogicalResourceId="NatInstance"
        )["StackResourceDetail"]
        name = detail.get("PhysicalResourceId")
        try:
            (found,) = self._ec2.describe_instances(InstanceIds=[name])[
                "Reservations"
            ][0]["Instances"]
        except ClientError as error:
            if "InvalidInstanceID" in error.response["Error"]["Code"]:
                return None
            raise
        state = found["State"]["Name"]
        if state in ("shutting-down", "terminated"):
            return None
        statuses = self._ec2.describe_instance_status(InstanceIds=[name])[
            "InstanceStatuses"
        ]
        checks = {
            status[kind]["Status"]
            for status in statuses
            for kind in ("SystemStatus", "InstanceStatus")
        }
        health = "initializing"
        if "impaired" in checks:
            health = "impaired"
        elif checks == {"ok"}:
            health = "ok"
        return Instance(name, state, health)

    def start(self, instance: Instance) -> None:
        self._ec2.start_instances(InstanceIds=[instance.id])

    def is_routed(self, stack: Stack, instance: Instance) -> bool:
        """Both private subnets must leave through this instance."""
        routes = self._default_routes(stack)
        return len(routes) == len(stack.route_tables) and all(
            route.get("InstanceId") == instance.id
            and route["State"] == "active"
            for route in routes.values()
        )

    def remove_dead_routes(self, stack: Stack) -> int:
        """Delete default routes to a NAT that is gone. They block a new one."""
        routes = self._default_routes(stack)
        if any(route["State"] != "blackhole" for route in routes.values()):
            raise SwitchError("default_route_in_use")
        for table in routes:
            self._ec2.delete_route(
                RouteTableId=table, DestinationCidrBlock=_ANYWHERE
            )
        return len(routes)

    def has_instance_left(self) -> bool:
        """Find a NAT that CloudFormation could not delete and gave up."""
        tag = "tag:aws:cloudformation:"
        found = self._ec2.describe_instances(
            Filters=[
                {"Name": f"{tag}stack-name", "Values": [self._name]},
                {"Name": f"{tag}logical-id", "Values": ["NatInstance"]},
                {
                    "Name": "instance-state-name",
                    "Values": ["pending", "running", "stopping", "stopped"],
                },
            ]
        )
        return bool(found["Reservations"])

    def _default_routes(self, stack: Stack) -> dict[str, dict[str, Any]]:
        tables = self._ec2.describe_route_tables(
            RouteTableIds=list(stack.route_tables)
        )["RouteTables"]
        return {
            table["RouteTableId"]: route
            for table in tables
            for route in table["Routes"]
            if route.get("DestinationCidrBlock") == _ANYWHERE
        }


def _reason(text: str) -> str:
    for pattern, reason in _FAILURES:
        if re.search(pattern, text, re.IGNORECASE):
            return reason
    return "stack_update_failed"
