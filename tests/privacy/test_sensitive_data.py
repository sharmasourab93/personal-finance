"""Check the sensitive data scan. Samples are joined here so none is stored."""

import os
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/check-sensitive-data.py"
_SPEC = spec_from_file_location("check_sensitive_data", SCRIPT)
scan = module_from_spec(_SPEC)
_SPEC.loader.exec_module(scan)

ACCOUNT = "9081" + "7263" + "5441"
SAMPLES = {
    "private-key": "-----BEGIN RSA " + "PRIVATE KEY-----",
    "aws-access-key": "AKIA" + "Q" * 16,
    "google-credential": "GOCSPX-" + "a" * 28,
    "github-token": "ghp_" + "a" * 36,
    "aws-resource-id": "sg-" + "0a1b2c3d4e5f60718",
    "aws-endpoint": "db.cluster-abc.ap-south-1." + "rds.amazonaws.com",
    "long-number": ACCOUNT,
    "card-number": " ".join(["4929", "1234", "5678", "9012"]),
    "phone-number": "98765" + "01234",
    "pan": "AAAPZ" + "9876" + "C",
    "ifsc": "HDFC0" + "009876",
    "upi-id": "someone" + "@okbank",
    "email-address": "someone" + "@mail.co.in",
}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    # Never touch the caller's index when invoked from a Git hook.
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def stage(repo, name, content):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    subprocess.run(["git", "add", "-f", "--", name], cwd=repo, check=True)
    return path


def run(repo):
    return subprocess.run(
        [sys.executable, SCRIPT], cwd=repo, capture_output=True, text=True
    )


def test_every_rule_has_a_sample():
    assert SAMPLES.keys() == scan.RULES.keys()


@pytest.mark.parametrize("rule", SAMPLES)
def test_each_rule_finds_its_value(rule):
    text = f'first line\nvalue = "{SAMPLES[rule]}"\n'
    assert list(scan.check({"a.py": text.encode()})) == [("a.py", 2, rule)]


@pytest.mark.parametrize(
    "text",
    [
        "someone@example.com someone@example.invalid noreply@anthropic.com",
        "0.123456789012 2026-12-31T00:00:00 1,00,000.00",
        "a" * 20 + "123456789012",  # Part of a checksum.
        "actions/checkout@v4 @pytest.mark.parametrize",
    ],
)
def test_ordinary_text_is_accepted(text):
    assert list(scan.check({"a.py": text.encode()})) == []


@pytest.mark.parametrize(
    "path",
    [
        "statement.PDF",
        "a/b/export.csv",
        "financial_data/notes.txt",
        "a/config.json",
        "client_secret_1.json",
        ".env.local",
    ],
)
def test_private_files_are_refused_and_ignored(path):
    assert list(scan.check({path: b""})) == [(path, 0, "private-file")]
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", path.lower()], cwd=ROOT
    )
    assert ignored.returncode == 0


def test_staged_content_is_checked_and_values_stay_hidden(repo):
    path = stage(repo, f"{ACCOUNT}.txt", f"\n{ACCOUNT}\n".encode())
    path.write_text("clean", encoding="utf-8")  # Not staged.
    result = run(repo)
    assert result.returncode == 1
    assert "<digits>.txt: long-number" in result.stdout
    assert "<digits>.txt:2: long-number" in result.stdout
    assert ACCOUNT not in result.stdout + result.stderr


def test_only_a_staged_allowlist_counts(repo):
    stage(repo, "a.txt", ACCOUNT.encode())
    allowlist = stage(repo, scan.ALLOWLIST, b"# Invented\n")
    allowlist.write_text(ACCOUNT, encoding="utf-8")
    assert run(repo).returncode == 1
    stage(repo, scan.ALLOWLIST, f"# Invented\n{ACCOUNT}\n".encode())
    assert run(repo).returncode == 0


def test_a_file_that_cannot_be_read_as_text_is_refused(repo):
    stage(repo, "a.txt", ACCOUNT.encode("utf-16"))
    result = run(repo)
    assert result.returncode == 1
    assert "a.txt: unreadable-file" in result.stdout


def test_the_hook_blocks_a_commit(repo):
    for source in (SCRIPT, ROOT / ".githooks/pre-commit"):
        name = source.relative_to(ROOT).as_posix()
        stage(repo, name, source.read_bytes()).chmod(0o755)
    stage(repo, "a.txt", ACCOUNT.encode())
    commit = [
        *("git", "-c", "user.name=test", "-c", "user.email=t@example.com"),
        *("-c", "core.hooksPath=.githooks", "commit", "-q", "-m", "test"),
    ]
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    refused = subprocess.run(
        commit, cwd=repo, env=environment, capture_output=True, text=True
    )
    assert refused.returncode != 0
    assert "a.txt:1: long-number" in refused.stdout + refused.stderr
    stage(repo, "a.txt", b"clean")
    subprocess.run(commit, cwd=repo, env=environment, check=True)
