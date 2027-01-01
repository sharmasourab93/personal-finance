"""Check that the delete workflow refuses every stack that holds data."""

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW = _ROOT / ".github/workflows/delete-cloudformation-stack.yml"

# A template that keeps its resources after a deletion, and its stack.
_DATA_STACKS = {
    "book-keeper-aurora.yml": "book-keeper-aurora",
    "email-reader-tables.yml": "email-reader-tables",
    "s3.yml": "attachments",
}


def test_every_template_with_data_is_known():
    templates = (_ROOT / "infra/cfn").glob("*.yml")
    kept = {
        path.name
        for path in templates
        if re.search(
            r"^\s+DeletionPolicy:", path.read_text("utf-8"), re.MULTILINE
        )
    }
    assert kept == set(_DATA_STACKS)


def test_stacks_with_data_are_refused():
    text = _WORKFLOW.read_text("utf-8")
    line = re.search(r"^\s+(\S+(?: \| \S+)+)\)$", text, re.MULTILINE)[1]
    assert sorted(line.split(" | ")) == sorted(_DATA_STACKS.values())


def test_a_run_is_a_preview_unless_a_person_turns_it_off():
    text = _WORKFLOW.read_text("utf-8")
    block = text.split("      preview_only:\n")[1].split("\n\n")[0]
    assert "default: true" in block
    delete = text.split("- name: Delete the stack\n")[1]
    assert delete.lstrip().startswith("if: ${{ !inputs.preview_only }}")
    assert "delete-stack " not in text.split("- name: Delete the stack\n")[0]
