#!/usr/bin/env bash
# Run from the repository root on the GitHub Actions Linux runner.
set -euo pipefail
BUILD_DIR="$(mktemp -d "$RUNNER_TEMP/email-reader-package.XXXXXX")"
CODE_DIR="$BUILD_DIR/function"
LAYER_DIR="$BUILD_DIR/layer"
mkdir -p "$CODE_DIR/email_reader" "$LAYER_DIR/python"

python -m pip install --disable-pip-version-check --quiet --no-compile --only-binary=:all: \
  --implementation cp --python-version 3.14 \
  --platform manylinux_2_34_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
  --target "$LAYER_DIR/python" -r email_reader/requirements.txt \
  >"$RUNNER_TEMP/email-reader-build.log" 2>&1 || {
    echo "::error::Linux dependency installation failed. No artifact will be deployed."
    exit 1
  }

# Keep the package at the ZIP root and copy discovery and extraction runtime files.
(
  cd email_reader
  find __init__.py lambda_handler.py execution_context.py email_discovery.py email_extraction.py \
    core dynamodb gmail pdf_processor s3 \
    -type d \( -name __pycache__ -o -name tests \) -prune \
    -o -type f -name '*.py' ! -path gmail/local.py ! -path gmail/authorize.py \
       -exec cp --parents -t "$CODE_DIR/email_reader/" -- {} +
)

# Lambda counts the function and layer together against its unzipped limit.
python - "$CODE_DIR" "$LAYER_DIR" "$BUILD_DIR" <<'PY'
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

code_dir, layer_dir, build_dir = map(Path, sys.argv[1:])
artifacts = (
    (code_dir, "email-reader-lambda.zip"),
    (layer_dir, "email-reader-dependencies.zip"),
)
excluded_suffixes = {".pyc", ".pyo", ".pyd", ".exe"}
uncompressed_size = 0
for source, name in artifacts:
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
        uncompressed_size += sum(entry.file_size for entry in archive.filelist)

if uncompressed_size > 250 * 1024 * 1024:
    raise SystemExit("::error::The function and layer exceed 250 MB unzipped.")
PY

mv "$BUILD_DIR/email-reader-lambda.zip" \
  "$BUILD_DIR/email-reader-dependencies.zip" "$RUNNER_TEMP/"
echo "Linux Email Reader function and layer ZIPs built and checked."
