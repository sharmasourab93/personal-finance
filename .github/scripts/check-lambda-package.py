"""Check each built handler in isolation before configuring deployment access."""

import os
import sys
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

HANDLERS = {
    "book-keeper": "lambda_handler.handler",
    "email-reader": "email_reader.lambda_handler.lambda_handler",
    "ledger": "ledger.lambda_handler.handler",
    "nat-switch": "nat_switch.lambda_handler.handler",
}


def verify(name):
    artifacts = Path(os.environ["RUNNER_TEMP"])
    module, function = HANDLERS[name].rsplit(".", 1)
    with TemporaryDirectory() as directory:
        task = Path(directory) / "task"
        layer = Path(directory) / "layer"
        with ZipFile(artifacts / f"{name}-lambda.zip") as code:
            for path in code.namelist():
                if not path.endswith(".py") or path.endswith(
                    ("/gmail/authorize.py", "/gmail/local.py")
                ):
                    raise SystemExit(f"Unexpected file in {name} code ZIP")
            code.extractall(task)
        with ZipFile(artifacts / f"{name}-dependencies.zip") as deps:
            if not all(path.startswith("python/") for path in deps.namelist()):
                raise SystemExit(f"Invalid {name} layer layout")
            deps.extractall(layer)

        # CI runs with -I -S so only the function and layer supply packages.
        sys.path[:0] = [str(task), str(layer / "python")]
        os.environ.pop("AURORA_CONNECTION", None)
        with patch("boto3.Session"):
            entry = import_module(module)
        if not callable(getattr(entry, function, None)):
            raise SystemExit(f"Missing handler {HANDLERS[name]}")
        print(f"Verified {name} handler and layer")


if __name__ == "__main__":
    verify(sys.argv[1])
