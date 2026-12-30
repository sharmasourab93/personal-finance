"""Select added or changed migrations by SQL-relative path and Git blob.

An optional third argument, such as "quality/", limits them to one folder.
"""

import os
import re
import subprocess
import sys
from pathlib import PurePosixPath

SQL_ROOT = "personal_finance/data-auto-deploy/sql"
OLD_ROOT = "data-auto-deploy/sql"


def inventory(revision, root):
    """Read the exact committed contents without checking out either tree."""
    tree = subprocess.check_output(
        ["git", "ls-tree", "-r", "-z", revision, "--", root]
    )
    entries = {}
    for record in tree.split(b"\0"):
        if not record:
            continue
        metadata, path = record.split(b"\t", 1)
        if path.endswith(b".sql"):
            name = os.fsdecode(path).removeprefix(root + "/")
            entries[name] = metadata.split()[-1]
    return entries


def migration_order(name):
    # Keep numeric ordering across schemas, independent of directory depth.
    parts = re.split(r"([0-9]+)", PurePosixPath(name).name)
    return [int(part) if part.isdigit() else part for part in parts], name


def changed_files(before, after, folder=""):
    previous = {}
    if before.strip("0"):
        previous = inventory(before, SQL_ROOT)
        if not previous:
            # The first push after the move still has the old parent tree.
            previous = inventory(before, OLD_ROOT)
    current = inventory(after, SQL_ROOT)
    for name in sorted(current, key=migration_order):
        if name.startswith(folder) and current[name] != previous.get(name):
            yield f"{SQL_ROOT}/{name}"


if __name__ == "__main__":
    for path in changed_files(*sys.argv[1:]):
        sys.stdout.buffer.write(os.fsencode(path) + b"\0")
