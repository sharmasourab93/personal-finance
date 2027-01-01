"""Check that the one Lambda workflow knows every Lambda."""

import json
import re
import runpy
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS = _ROOT / ".github/scripts"
_WORKFLOW = (_ROOT / ".github/workflows/deploy-lambda.yml").read_text("utf-8")
_HANDLERS = runpy.run_path(str(_SCRIPTS / "check-lambda-package.py"))[
    "HANDLERS"
]


def test_every_lambda_can_be_chosen():
    block = _WORKFLOW.split("        options:\n")[1].split(
        "      preview_only:"
    )[0]
    options = re.findall(r"- (\S+)", block)
    assert sorted(options) == sorted([*_HANDLERS, "all"])


def test_all_deploys_every_lambda():
    names = json.loads(re.search(r"== 'all' && '(\[.+?\])'", _WORKFLOW)[1])
    assert sorted(names) == sorted(_HANDLERS)


def test_every_template_has_a_lambda():
    templates = (_ROOT / "infra/cfn").glob("*-lambda.yml")
    names = {path.name.removesuffix("-lambda.yml") for path in templates}
    assert names == set(_HANDLERS)


@pytest.mark.parametrize("name", sorted(_HANDLERS))
def test_the_scripts_know_the_lambda(name):
    package = _ROOT / "personal_finance" / name.replace("-", "_")
    assert (package / "requirements.txt").is_file()
    build = (_SCRIPTS / "build-lambda.sh").read_text("utf-8")
    prepare = (_SCRIPTS / "package-lambda.sh").read_text("utf-8")
    assert re.search(rf"^  (\S+ \| )*{name}( \| \S+)*\)$", build, re.MULTILINE)
    assert re.search(rf"^  {name}\) SETTINGS=", prepare, re.MULTILINE)
