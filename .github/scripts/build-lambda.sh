#!/usr/bin/env bash
# Run from the repository root with the environment supplied by the Lambda workflow.
set -euo pipefail
BUILD_DIR="$(mktemp -d "$RUNNER_TEMP/book-keeper-package.XXXXXX")"
CODE_DIR="$BUILD_DIR/function"
LAYER_DIR="$BUILD_DIR/layer"
mkdir -p "$CODE_DIR" "$LAYER_DIR/python"
python -m pip install --disable-pip-version-check --quiet --no-compile --only-binary=:all: \
  --implementation cp --python-version 3.14 \
  --platform manylinux_2_34_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
  --target "$LAYER_DIR/python" -r personal_finance/book_keeper/requirements.txt \
  >"$RUNNER_TEMP/lambda-build.log" 2>&1 || {
    echo "::error::Linux dependency installation failed. No artifact will be deployed."
    exit 1
  }
# Copy application Python files only; config files and PDFs stay out of the ZIP.
(
  cd personal_finance/book_keeper
  find . -type d \( -name tests -o -name __pycache__ -o -name .venv -o -name venv -o -name .git \) -prune \
    -o -type f -name '*.py' -exec cp --parents -t "$CODE_DIR/" -- {} +
)

python - "$CODE_DIR" "$LAYER_DIR" "$BUILD_DIR" <<'PY'
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

code_dir, layer_dir, build_dir = map(Path, sys.argv[1:])
excluded_suffixes = {".pyc", ".pyo", ".pyd", ".exe"}
uncompressed_size = 0
for source, name in (
    (code_dir, "book-keeper-lambda.zip"),
    (layer_dir, "book-keeper-dependencies.zip"),
):
    path = build_dir / name
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for file in sorted(source.rglob("*")):
            relative = file.relative_to(source)
            if (
                file.is_file()
                and "__pycache__" not in relative.parts
                and file.suffix not in excluded_suffixes
            ):
                archive.write(file, relative.as_posix())

    with ZipFile(path) as archive:
        if not archive.filelist or archive.testzip() is not None:
            raise SystemExit(f"::error::{name} is empty or invalid.")
        size = sum(entry.file_size for entry in archive.filelist)
        uncompressed_size += size
        print(f"{name}: {size:,} bytes unzipped.")

if uncompressed_size > 250 * 1024 * 1024:
    raise SystemExit("::error::The function and layer exceed 250 MB unzipped.")
PY

mv "$BUILD_DIR/book-keeper-lambda.zip" \
  "$BUILD_DIR/book-keeper-dependencies.zip" "$RUNNER_TEMP/"
echo "Linux BookKeeper function and dependency layer ZIPs built and checked."
