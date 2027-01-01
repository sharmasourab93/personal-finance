"""Check the limits of the user and the roles that deploy the project."""

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_TEMPLATES = _ROOT / "infra/cfn"
_ACCESS = (_TEMPLATES / "access.yml").read_text("utf-8")
_ACTION = re.compile(
    r"^ +(?:- |Action: )([a-z0-9-]+:[A-Za-z*]+)$", re.MULTILINE
)

# CloudFormation has the rights to create these. Before you add a type here,
# add its rights to access.yml, or its deployment fails.
_KNOWN_TYPES = {
    "AWS::CloudWatch::Alarm",
    "AWS::CloudWatch::Dashboard",
    "AWS::CloudWatch::LogAlarm",
    "AWS::DynamoDB::Table",
    "AWS::EC2::EIP",
    "AWS::EC2::Instance",
    "AWS::EC2::InternetGateway",
    "AWS::EC2::NatGateway",
    "AWS::EC2::Route",
    "AWS::EC2::RouteTable",
    "AWS::EC2::SecurityGroup",
    "AWS::EC2::SecurityGroupEgress",
    "AWS::EC2::SecurityGroupIngress",
    "AWS::EC2::Subnet",
    "AWS::EC2::SubnetRouteTableAssociation",
    "AWS::EC2::VPC",
    "AWS::EC2::VPCEndpoint",
    "AWS::EC2::VPCGatewayAttachment",
    "AWS::Events::EventBus",
    "AWS::Events::Rule",
    "AWS::IAM::InstanceProfile",
    "AWS::IAM::Policy",
    "AWS::IAM::Role",
    "AWS::IAM::RolePolicy",
    "AWS::Lambda::EventInvokeConfig",
    "AWS::Lambda::EventSourceMapping",
    "AWS::Lambda::Function",
    "AWS::Lambda::LayerVersion",
    "AWS::Lambda::Permission",
    "AWS::Logs::LogGroup",
    "AWS::RDS::DBCluster",
    "AWS::RDS::DBInstance",
    "AWS::RDS::DBSubnetGroup",
    "AWS::S3::Bucket",
    "AWS::S3::BucketPolicy",
    "AWS::SNS::Subscription",
    "AWS::SNS::Topic",
    "AWS::SNS::TopicPolicy",
    "AWS::SQS::Queue",
    "AWS::SQS::QueuePolicy",
    "AWS::SSM::Document",
    "AWS::Scheduler::ScheduleGroup",
}


def _resources(text: str) -> dict[str, tuple[str, str]]:
    """Return the type and the text of each resource."""
    body = re.split(r"^Resources:\n", text, flags=re.MULTILINE)[1]
    body = re.split(r"^\w+:", body, flags=re.MULTILINE)[0]
    parts = re.split(r"^  (\w+):\n", body, flags=re.MULTILINE)[1:]
    return {
        name: (re.search(r"^    Type: (\S+)$", block, re.MULTILINE)[1], block)
        for name, block in zip(parts[::2], parts[1::2])
    }


def _statements(block: str) -> list[str]:
    return re.split(r"^ +- Sid: ", block, flags=re.MULTILINE)[1:]


def _statement(sid: str) -> str:
    found = [
        statement
        for _, block in _resources(_ACCESS).values()
        for statement in _statements(block)
        if statement.startswith(f"{sid}\n")
    ]
    assert len(found) == 1
    return found[0]


def _others() -> dict[str, dict[str, tuple[str, str]]]:
    return {
        path.name: _resources(path.read_text("utf-8"))
        for path in sorted(_TEMPLATES.glob("*.yml"))
        if path.name != "access.yml"
    }


def test_every_type_of_resource_has_its_rights():
    used = {
        kind
        for resources in _others().values()
        for kind, _ in resources.values()
    }
    assert used == _KNOWN_TYPES


def test_every_name_is_protected():
    # The roles of this stack are denied by this part of their name.
    names = re.findall(
        r"^      (?:UserName|RoleName|ManagedPolicyName): (.+)$",
        _ACCESS,
        re.MULTILINE,
    )
    kinds = [kind for kind, _ in _resources(_ACCESS).values()]
    assert len(names) == len(kinds)
    prefix = '!Sub "${ProjectName}-${EnvironmentName}-access-'
    assert all(name.startswith(prefix) for name in names)


def test_the_user_can_only_take_on_a_role():
    _, block = _resources(_ACCESS)["User"]
    assert _ACTION.findall(block) == ["sts:AssumeRole"]
    assert "ManagedPolicyArns" not in block
    assert "AWS::IAM::AccessKey" not in _ACCESS


def test_the_stack_protects_itself():
    stack = _statement("NeverChangeThisStack")
    assert "Effect: Deny" in stack
    assert "Action: cloudformation:*" in stack
    assert "stack/${ProjectName}-${EnvironmentName}-access/*" in stack

    roles = _statement("NeverChangeTheseRoles")
    assert "Effect: Deny" in roles
    assert "Action: iam:*" in roles
    assert "role/${ProjectName}-${EnvironmentName}-access-*" in roles


def test_no_right_covers_a_whole_service():
    allowed = [
        action
        for name, (_, block) in _resources(_ACCESS).items()
        # The boundary gives no rights. It only limits them.
        if name != "WorkloadBoundary"
        for statement in _statements(block)
        if "Effect: Allow" in statement
        for action in _ACTION.findall(statement)
    ]
    assert allowed
    assert not [action for action in allowed if action.endswith(":*")]
    assert not re.search(r"""Action: ["']?\*""", _ACCESS)


def test_nothing_can_delete_data():
    deleting = {
        "dynamodb:DeleteTable",
        "rds:DeleteDBCluster",
        "s3:DeleteBucket",
        "s3:DeleteObject",
        "s3:DeleteObjectVersion",
    }
    never = _statement("NeverDeleteData")
    assert "Effect: Deny" in never
    assert set(_ACTION.findall(never)) == deleting
    assert not deleting & set(_ACTION.findall(_ACCESS.replace(never, "")))


def test_a_new_role_needs_the_boundary():
    for sid in ("WriteRolesWithBoundary", "AttachKnownPoliciesWithBoundary"):
        assert "iam:PermissionsBoundary: !Ref WorkloadBoundary" in _statement(
            sid
        )
    for action in (
        "iam:CreateRole",
        "iam:PutRolePolicy",
        "iam:AttachRolePolicy",
    ):
        allowed = [
            statement.split("\n")[0]
            for _, block in _resources(_ACCESS).values()
            for statement in _statements(block)
            if "Effect: Allow" in statement
            and action in _ACTION.findall(statement)
        ]
        assert len(allowed) == 1
        assert allowed[0].endswith("WithBoundary")
    assert "iam:DeleteRolePermissionsBoundary" not in _ACCESS


def test_the_boundary_covers_the_roles_of_the_templates():
    _, boundary = _resources(_ACCESS)["WorkloadBoundary"]
    limit = set(_ACTION.findall(boundary))
    missing = {
        (template, name): actions
        for template, resources in _others().items()
        for name, (kind, block) in resources.items()
        if kind == "AWS::IAM::Role"
        and (
            actions := set(_ACTION.findall(block)) - limit - {"sts:AssumeRole"}
        )
    }
    assert not missing


def test_no_private_number_is_stored():
    assert not re.search(r"\b\d{12}\b|\bi-[a-f0-9]{8,}\b", _ACCESS)


def test_the_delete_workflow_refuses_this_stack():
    workflow = _ROOT / ".github/workflows/delete-cloudformation-stack.yml"
    assert re.search(
        r"^ +access\)$", workflow.read_text("utf-8"), re.MULTILINE
    )
