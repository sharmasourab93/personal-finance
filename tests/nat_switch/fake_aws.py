"""A small network stack, its NAT and the work, with made-up identifiers."""

import functools

import boto3
from botocore import xform_name
from botocore.exceptions import ClientError
from botocore.validate import validate_parameters

STACK = "example-network"
STACK_ID = "stack-example"
TABLES = ("rtb-a", "rtb-b")
ON = "NatInstanceSingle"
OFF = "None"
NO_ROOM = (
    "We currently do not have sufficient t3a.nano capacity in the "
    "Availability Zone you requested. (Service: Ec2)"
)


def client_error(code, message="made up"):
    return ClientError({"Error": {"Code": code, "Message": message}}, "Test")


def event(status, reason="", resource="resource"):
    return {
        "StackId": STACK_ID,
        "PhysicalResourceId": resource,
        "ResourceStatus": status,
        "ResourceStatusReason": reason,
    }


# The tests replace boto3.client, so keep the real one.
_real_client = boto3.client


@functools.cache
def _inputs(service):
    model = _real_client(service, region_name="us-east-1").meta.service_model
    return {
        xform_name(name): model.operation_model(name).input_shape
        for name in model.operation_names
    }


class _Client:
    """Refuse a request that the real service would not understand."""

    def __init__(self, aws, service):
        self._aws = aws
        self._inputs = _inputs(service)

    def __getattr__(self, name):
        answer = getattr(self._aws, name)
        shape = self._inputs[name]

        @functools.wraps(answer)
        def call(**request):
            validate_parameters(request, shape)
            self._aws.calls.append(name)
            if name in self._aws.errors:
                raise self._aws.errors[name]
            return answer(**request)

        return call

    def get_paginator(self, name):
        call = getattr(self, name)

        class Paginator:
            def paginate(self, **request):
                return [call(**request)]

        return Paginator()


class FakeAws:
    def __init__(self, mode=OFF):
        self.calls = []
        self.errors = {}
        self.requests = []
        self.now = 0
        self.seconds = 900
        self.status = "UPDATE_COMPLETE"
        self.mode = mode
        self.has_output = True
        self.exists = True
        # How the next updates end: None works, and a text is a failure.
        self.outcomes = []
        self.busy_answers = 0
        self.updating = 0
        self.events = []
        self.instances = {}
        self.routes = {}
        self.health = "ok"
        self.stays_behind = False
        self.queues = {
            "example-email-reader-extraction": [0, 0, 0],
            "example-sqs-attachment-ingestion": [0, 0, 0],
        }
        self.logs = {}
        self.count = 0
        if mode == ON:
            self._create()

    def client(self, service, config=None):
        return _Client(self, service)

    # Time. Every wait brings the work of AWS closer to its end.
    def sleep(self, seconds):
        self.now += seconds
        if self.updating:
            self.updating -= 1
            if not self.updating:
                self._finish()
        for instance in self.instances.values():
            following = {"pending": "running", "stopping": "stopped"}
            state = instance["state"]
            instance["state"] = following.get(state, state)
            if state == "running":
                instance["health"] = self.health

    def seconds_left(self):
        return self.seconds - self.now

    def _create(self):
        self.count += 1
        name = f"i-example{self.count}"
        self.instances = {name: {"state": "running", "health": self.health}}
        self.routes = {
            table: {"InstanceId": name, "State": "active"} for table in TABLES
        }

    def _finish(self):
        wanted, failure = self._pending
        if failure is None:
            self.mode = wanted
            self.status = "UPDATE_COMPLETE"
            if wanted == ON:
                self._create()
            elif not self.stays_behind:
                self.instances, self.routes = {}, {}
            return
        self.status = "UPDATE_ROLLBACK_COMPLETE"
        # Newest first. Only the oldest failure is the cause.
        self.events = [
            event("UPDATE_ROLLBACK_COMPLETE", resource=STACK_ID),
            event("CREATE_FAILED", "Resource creation cancelled"),
            event("CREATE_FAILED", failure),
            event("UPDATE_IN_PROGRESS", "User Initiated", STACK_ID),
            event("CREATE_FAILED", "An older and different problem"),
        ]

    # CloudFormation
    def describe_stacks(self, StackName):
        if not self.exists:
            raise client_error(
                "ValidationError", f"Stack with id {StackName} does not exist"
            )
        outputs = {"PrivateRouteTableIds": ",".join(TABLES)}
        if self.has_output:
            outputs["ActiveEgressMode"] = self.mode
        return {
            "Stacks": [
                {
                    "StackStatus": self.status,
                    "Parameters": [
                        {"ParameterKey": "VpcCidr", "ParameterValue": "x"},
                        {
                            "ParameterKey": "EgressMode",
                            "ParameterValue": self.mode,
                        },
                        {
                            "ParameterKey": "NatInstanceType",
                            "ParameterValue": "t3.micro",
                        },
                    ],
                    "Outputs": [
                        {"OutputKey": key, "OutputValue": value}
                        for key, value in outputs.items()
                    ],
                }
            ]
        }

    def update_stack(self, StackName, UsePreviousTemplate, Parameters):
        assert StackName == STACK and UsePreviousTemplate
        if self.busy_answers:
            self.busy_answers -= 1
            raise client_error(
                "ValidationError",
                "Stack is in UPDATE_IN_PROGRESS state and can not be updated.",
            )
        request = {
            item["ParameterKey"]: item.get("ParameterValue", "previous")
            for item in Parameters
        }
        self.requests.append(request)
        if request["EgressMode"] == self.mode:
            raise client_error(
                "ValidationError", "No updates are to be performed."
            )
        failure = self.outcomes.pop(0) if self.outcomes else None
        self._pending = (request["EgressMode"], failure)
        self.status = "UPDATE_IN_PROGRESS"
        self.updating = 3

    def describe_stack_events(self, StackName):
        return {"StackEvents": self.events}

    def describe_stack_resource(self, StackName, LogicalResourceId):
        assert LogicalResourceId == "NatInstance"
        name = f"i-example{self.count}"
        return {"StackResourceDetail": {"PhysicalResourceId": name}}

    # EC2
    def describe_instances(self, InstanceIds=None, Filters=None):
        if Filters is not None:
            states = Filters[2]["Values"]
            found = [
                i for i in self.instances.values() if i["state"] in states
            ]
            return {"Reservations": [{"Instances": found}] if found else []}
        instance = self.instances.get(InstanceIds[0])
        if instance is None:
            raise client_error("InvalidInstanceID.NotFound")
        found = {"State": {"Name": instance["state"]}}
        return {"Reservations": [{"Instances": [found]}]}

    def describe_instance_status(self, InstanceIds):
        instance = self.instances[InstanceIds[0]]
        if instance["state"] != "running":
            return {"InstanceStatuses": []}
        status = {"Status": instance["health"]}
        return {
            "InstanceStatuses": [
                {"SystemStatus": {"Status": "ok"}, "InstanceStatus": status}
            ]
        }

    def start_instances(self, InstanceIds):
        instance = self.instances[InstanceIds[0]]
        instance |= {"state": "pending", "health": "initializing"}

    def describe_route_tables(self, RouteTableIds):
        assert tuple(RouteTableIds) == TABLES
        local = {"DestinationCidrBlock": "10.0.0.0/16", "State": "active"}
        return {
            "RouteTables": [
                {
                    "RouteTableId": table,
                    "Routes": [
                        local,
                        *(
                            [
                                {
                                    "DestinationCidrBlock": "0.0.0.0/0",
                                    **self.routes[table],
                                }
                            ]
                            if table in self.routes
                            else []
                        ),
                    ],
                }
                for table in RouteTableIds
            ]
        }

    def delete_route(self, RouteTableId, DestinationCidrBlock):
        assert DestinationCidrBlock == "0.0.0.0/0"
        del self.routes[RouteTableId]

    # SQS and logs
    def get_queue_url(self, QueueName):
        assert QueueName in self.queues
        return {"QueueUrl": QueueName}

    def get_queue_attributes(self, QueueUrl, AttributeNames):
        counts = map(str, self.queues[QueueUrl])
        return {"Attributes": dict(zip(AttributeNames, counts, strict=True))}

    def filter_log_events(self, logGroupName, startTime, filterPattern):
        lines = self.logs.get(logGroupName, [])
        return {"events": [{"message": line} for line in lines]}
