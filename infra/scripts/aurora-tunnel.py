"""Start, stop, or connect to the BookKeeper Aurora tunnel stack."""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep


def aws_command(aws, *arguments, capture=False, env=None):
    result = subprocess.run(
        [*aws, *arguments],
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        env=env,
    )
    return result.stdout.strip() if capture else None


def session_environment(port):
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as exc:
            raise ValueError(
                f"Local port {port} is unavailable. Close the existing tunnel "
                "or other listener before connecting."
            ) from exc

    if shutil.which("session-manager-plugin"):
        return None

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        plugin_directory = (
            Path(local_app_data) / "PersonalFinance" / "AuroraTunnel"
        )
        if (plugin_directory / "session-manager-plugin.exe").is_file():
            environment = os.environ.copy()
            environment["PATH"] = (
                f"{plugin_directory}{os.pathsep}{environment.get('PATH', '')}"
            )
            return environment

    raise ValueError(
        "Install the AWS Session Manager plugin before connecting."
    )


def tunnel_target(aws, stack_name, fallback_instance_id):
    try:
        response = aws_command(
            aws,
            "cloudformation",
            "describe-stacks",
            "--stack-name",
            stack_name,
            "--query",
            "Stacks[0].Outputs",
            "--output",
            "json",
            capture=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr or ""
        if (
            not fallback_instance_id
            or "(ValidationError)" not in detail
            or f"Stack with id {stack_name} does not exist" not in detail
        ):
            raise
        if not re.fullmatch(r"i-[a-f0-9]+", fallback_instance_id):
            raise ValueError(
                "The fallback EC2 instance ID is invalid."
            ) from exc
        print(f"Stack {stack_name} is absent. Using the fallback instance.")
        return fallback_instance_id, None

    outputs = {
        output["OutputKey"]: output["OutputValue"]
        for output in (json.loads(response) or [])
    }
    instance_id = outputs.get("TunnelInstanceId", "")
    document = outputs.get("TunnelSessionDocument", "")
    if (
        not re.fullmatch(r"i-[a-f0-9]+", instance_id)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]{3,128}", document)
        or outputs.get("LocalPort") != "15432"
    ):
        raise ValueError(
            f"Stack {stack_name} lacks the expected tunnel outputs."
        )
    return instance_id, document


def resize_tunnel(aws, instance_id, state, instance_type):
    """Change the size of a stopped host. A running host is never resized."""
    current = aws_command(
        aws,
        "ec2",
        "describe-instances",
        "--instance-ids",
        instance_id,
        "--query",
        "Reservations[0].Instances[0].InstanceType",
        "--output",
        "text",
        capture=True,
    )
    if current == instance_type:
        return
    if state != "stopped":
        raise ValueError(
            f"The tunnel is running as {current}. Stop it before changing "
            f"it to {instance_type}."
        )
    print(
        f"Changing the tunnel from {current} to {instance_type}.", flush=True
    )
    aws_command(
        aws,
        "ec2",
        "modify-instance-attribute",
        "--instance-id",
        instance_id,
        "--instance-type",
        json.dumps({"Value": instance_type}),
        capture=True,
    )


def manage_tunnel(
    aws, stack_name, action, fallback_instance_id=None, instance_type=None
):
    instance_id, document = tunnel_target(
        aws, stack_name, fallback_instance_id if action != "connect" else None
    )
    environment = session_environment(15432) if action == "connect" else None
    instance = ("--instance-ids", instance_id)
    state = aws_command(
        aws,
        "ec2",
        "describe-instances",
        *instance,
        "--query",
        "Reservations[0].Instances[0].State.Name",
        "--output",
        "text",
        capture=True,
    )
    if state not in {"pending", "running", "stopping", "stopped"}:
        raise ValueError(f"The tunnel instance is in state {state}.")

    if action == "stop":
        if state == "pending":
            aws_command(aws, "ec2", "wait", "instance-running", *instance)
        if state in {"pending", "running"}:
            aws_command(aws, "ec2", "stop-instances", *instance, capture=True)
        if state != "stopped":
            aws_command(aws, "ec2", "wait", "instance-stopped", *instance)
        print("The tunnel instance is stopped.")
        return

    if state == "stopping":
        aws_command(aws, "ec2", "wait", "instance-stopped", *instance)
        state = "stopped"
    if instance_type:
        resize_tunnel(aws, instance_id, state, instance_type)
    if state == "stopped":
        print("Starting the tunnel instance.", flush=True)
        aws_command(aws, "ec2", "start-instances", *instance, capture=True)
    if state != "running":
        aws_command(aws, "ec2", "wait", "instance-running", *instance)

    if document is None:
        print(
            "The tunnel instance is running. Connect using the local launcher."
        )
        return

    print(
        "Waiting for Session Manager to connect to the instance.", flush=True
    )
    deadline = monotonic() + 240
    while True:
        status = aws_command(
            aws,
            "ssm",
            "get-connection-status",
            "--target",
            instance_id,
            "--query",
            "Status",
            "--output",
            "text",
            capture=True,
        )
        if status == "connected":
            break
        if monotonic() >= deadline:
            raise ValueError(
                "Session Manager has not connected to the tunnel instance."
            )
        sleep(5)

    if action == "start":
        print("The tunnel instance is ready for Session Manager.")
        return

    print("Opening the Aurora tunnel at 127.0.0.1:15432.", flush=True)
    aws_command(
        aws,
        "ssm",
        "start-session",
        "--target",
        instance_id,
        "--document-name",
        document,
        env=environment,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "connect"))
    parser.add_argument(
        "--stack-name",
        default="personal-finance-dev-book-keeper-aurora-tunnel",
    )
    parser.add_argument(
        "--fallback-instance-id",
        help="Existing EC2 instance to start or stop if the tunnel stack is absent.",
    )
    parser.add_argument(
        "--instance-type",
        choices=("t4g.nano", "t4g.micro", "t4g.small", "c7g.medium"),
        help="Size to use when starting. Keeps the current size if omitted.",
    )
    parser.add_argument(
        "--profile",
        help="AWS CLI profile. Defaults to the local tunnel profile when AWS "
        "credentials or a profile are not set in the environment.",
    )
    parser.add_argument("--region", default="ap-south-1")
    args = parser.parse_args()

    aws = ["aws", "--no-cli-pager", "--region", args.region]
    if args.profile:
        aws.extend(("--profile", args.profile))
    elif not any(
        os.environ.get(name)
        for name in ("AWS_ACCESS_KEY_ID", "AWS_PROFILE", "AWS_DEFAULT_PROFILE")
    ):
        aws.extend(("--profile", "personal-finance-aurora-tunnel"))
    try:
        manage_tunnel(
            aws,
            args.stack_name,
            args.action,
            args.fallback_instance_id,
            args.instance_type,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip() or str(exc)
        print(f"Aurora tunnel: {detail}", file=sys.stderr)
        if "InsufficientInstanceCapacity" in detail:
            print(
                "AWS has no free hosts of this size. Try another "
                "--instance-type, or try again later.",
                file=sys.stderr,
            )
        return 1
    except (OSError, ValueError) as exc:
        print(f"Aurora tunnel: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
