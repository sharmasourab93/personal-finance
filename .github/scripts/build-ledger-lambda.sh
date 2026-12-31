#!/usr/bin/env bash
# Run from the repository root on the GitHub Actions Linux runner.
set -euo pipefail
BUILD_DIR="$(mktemp -d "$RUNNER_TEMP/ledger-package.XXXXXX")"
CODE_DIR="$BUILD_DIR/function"
LAYER_DIR="$BUILD_DIR/layer"
mkdir -p "$CODE_DIR" "$LAYER_DIR/python"

python -m pip install --disable-pip-version-check --quiet --no-compile --only-binary=:all: \
  --implementation cp --python-version 3.14 \
  --platform manylinux_2_34_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
  --target "$LAYER_DIR/python" -r personal_finance/ledger/requirements.txt \
  >"$RUNNER_TEMP/ledger-build.log" 2>&1 || {
    echo "::error::Linux dependency installation failed. No artifact will be deployed."
    exit 1
  }

# The Aurora client is the only part of BookKeeper that the ledger uses. The
# package check fails when the ledger starts to import more.
(
  cd personal_finance
  find ledger -type d -name __pycache__ -prune \
    -o -type f -name '*.py' -exec cp --parents -t "$CODE_DIR/" -- {} +
  cp --parents -t "$CODE_DIR/" book_keeper/__init__.py \
    book_keeper/database_writer/__init__.py \
    book_keeper/database_writer/aurora_client.py
)

# Lambda counts the function and layer together against its unzipped limit.
python - "$CODE_DIR" "$LAYER_DIR" "$RUNNER_TEMP" <<'PY'
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

code_dir, layer_dir, output_dir = map(Path, sys.argv[1:])
excluded_suffixes = {".pyc", ".pyo", ".pyd", ".exe"}
total = 0
for source, name in (
    (code_dir, "ledger-lambda.zip"),
    (layer_dir, "ledger-dependencies.zip"),
):
    with ZipFile(output_dir / name, "w", ZIP_DEFLATED) as archive:
        for file in sorted(source.rglob("*")):
            relative = file.relative_to(source)
            if (
                file.is_file()
                and "__pycache__" not in relative.parts
                and file.suffix not in excluded_suffixes
            ):
                archive.write(file, relative.as_posix())
    with ZipFile(output_dir / name) as archive:
        if not archive.filelist or archive.testzip() is not None:
            raise SystemExit(f"::error::{name} is empty or invalid.")
        size = sum(entry.file_size for entry in archive.filelist)
    total += size
    print(f"{name}: {size:,} bytes unzipped.")

if total > 250 * 1024 * 1024:
    raise SystemExit("::error::The function and layer exceed 250 MB unzipped.")
PY
echo "Linux ledger function and layer ZIPs built and checked."
