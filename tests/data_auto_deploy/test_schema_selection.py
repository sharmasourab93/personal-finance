"""Check the workflow selection against isolated Git trees without AWS."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/select-schema-files.py"
SQL = Path("personal_finance/data-auto-deploy/sql")


def snapshot(repo):
    subprocess.run(["git", "add", "--", "."], cwd=repo, check=True)
    return subprocess.check_output(
        ["git", "write-tree"], cwd=repo, text=True
    ).strip()


def select(repo, before, after, *folder):
    data = subprocess.check_output(
        [sys.executable, SCRIPT, before, after, *folder], cwd=repo
    )
    return [os.fsdecode(path) for path in data.split(b"\0") if path]


@pytest.fixture
def moved_sql(tmp_path, monkeypatch):
    # Never inherit the caller's index when invoked from a Git hook.
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    old = tmp_path / "data-auto-deploy/sql"
    shutil.copytree(ROOT / SQL, old)
    before = snapshot(tmp_path)
    (tmp_path / SQL).parent.mkdir(parents=True)
    old.rename(tmp_path / SQL)
    return before


def test_move_alone_selects_nothing(tmp_path, moved_sql):
    after = snapshot(tmp_path)
    assert select(tmp_path, moved_sql, after) == []
    initial = select(tmp_path, "0" * 40, after)
    assert sorted(initial) == sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / SQL).rglob("*.sql")
    )


def test_move_with_edits_and_new_files(tmp_path, moved_sql):
    root = tmp_path / SQL
    edited = next((root / "source").glob("0008*.sql"))
    edited.write_text("SELECT 1;", encoding="utf-8")
    (root / "ledger/10_new.sql").write_text("SELECT 2;", encoding="utf-8")
    (root / "analytics/2 new.sql").write_text("SELECT 3;", encoding="utf-8")
    after = snapshot(tmp_path)
    assert select(tmp_path, moved_sql, after) == [
        (SQL / "analytics/2 new.sql").as_posix(),
        edited.relative_to(tmp_path).as_posix(),
        (SQL / "ledger/10_new.sql").as_posix(),
    ]
    assert select(tmp_path, after, after) == []
    # A new identity must be checked by the runner even for identical SQL.
    edited.rename(root / "source/11_renamed.sql")
    assert select(tmp_path, after, snapshot(tmp_path)) == [
        (SQL / "source/11_renamed.sql").as_posix()
    ]


def test_a_pull_request_selects_only_checks(tmp_path, moved_sql):
    before = snapshot(tmp_path)
    root = tmp_path / SQL
    (root / "source/9999_new.sql").write_text("SELECT 1;", encoding="utf-8")
    (root / "quality/9999_new.sql").write_text("SELECT 1;", encoding="utf-8")
    after = snapshot(tmp_path)
    assert len(select(tmp_path, before, after)) == 2
    assert select(tmp_path, before, after, "quality/") == [
        (SQL / "quality/9999_new.sql").as_posix()
    ]


def test_migrations_share_one_number_sequence():
    """The runner orders by number, so a ledger file must follow its source."""
    numbers = sorted(
        int(path.name[:4])
        for folder in ("source", "ledger", "analytics")
        for path in (ROOT / SQL / folder).glob("*.sql")
    )
    assert numbers == list(range(1, len(numbers) + 1))
