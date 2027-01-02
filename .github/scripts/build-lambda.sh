#!/usr/bin/env bash
# Build the function and layer ZIPs of one Lambda: build-lambda.sh <name>.
# Run from the repository root with RUNNER_TEMP set.
set -euo pipefail
NAME="${1:?Name the Lambda to build.}"
PACKAGE="${NAME//-/_}"
SOURCE="personal_finance/$PACKAGE"
case "$NAME" in
  book-keeper | email-reader | ledger) ;;
  *) echo "::error::Unknown Lambda: $NAME"; exit 1 ;;
esac
BUILD_DIR="$(mktemp -d "$RUNNER_TEMP/$NAME-package.XXXXXX")"
CODE_DIR="$BUILD_DIR/function"
LAYER_DIR="$BUILD_DIR/layer"
mkdir -p "$CODE_DIR" "$LAYER_DIR/python"

# The same versions as in the tests.
bash .github/scripts/install-locked.sh --constraints "$BUILD_DIR/constraints.txt"
python -m pip install --disable-pip-version-check --quiet --no-compile --only-binary=:all: \
  --implementation cp --python-version 3.14 \
  --platform manylinux_2_34_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
  --target "$LAYER_DIR/python" -r "$SOURCE/requirements.txt" -c "$BUILD_DIR/constraints.txt" \
  >"$RUNNER_TEMP/$NAME-build.log" 2>&1 || {
    echo "::error::Linux dependency installation failed. No artifact will be deployed."
    exit 1
  }

# Copy application Python files only. Config files and PDFs stay out of the ZIP.
case "$NAME" in
  book-keeper)
    # This ZIP is flat. Its lambda_handler.py restores the package name.
    (
      cd "$SOURCE"
      find . -type d \( -name tests -o -name __pycache__ -o -name .venv -o -name venv -o -name .git \) -prune \
        -o -type f -name '*.py' -exec cp --parents -t "$CODE_DIR/" -- {} +
    ) ;;
  email-reader)
    # Only the files that discovery and extraction need, without the Gmail login tools.
    mkdir -p "$CODE_DIR/$PACKAGE"
    (
      cd "$SOURCE"
      find __init__.py lambda_handler.py execution_context.py email_discovery.py email_extraction.py extraction_queue.py \
        core dynamodb file_processor gmail s3 \
        -type d \( -name __pycache__ -o -name tests \) -prune \
        -o -type f -name '*.py' ! -path gmail/local.py ! -path gmail/authorize.py \
           -exec cp --parents -t "$CODE_DIR/$PACKAGE/" -- {} +
    ) ;;
  ledger)
    # The ledger uses no other package of this repository. The package check
    # fails when it starts to import one.
    (
      cd personal_finance
      find "$PACKAGE" -type d -name __pycache__ -prune \
        -o -type f -name '*.py' -exec cp --parents -t "$CODE_DIR/" -- {} +
    ) ;;
esac

# Lambda counts the function and layer together against its unzipped limit.
python - "$NAME" "$CODE_DIR" "$LAYER_DIR" "$BUILD_DIR" <<'PY'
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

lambda_name = sys.argv[1]
code_dir, layer_dir, build_dir = map(Path, sys.argv[2:])
excluded_suffixes = {".pyc", ".pyo", ".pyd", ".exe"}
discovery_documents = Path("python/googleapiclient/discovery_cache/documents")
gmail_document = discovery_documents / "gmail.v1.json"
if lambda_name == "email-reader" and not (layer_dir / gmail_document).is_file():
    raise SystemExit("::error::The layer is missing Gmail v1's discovery document.")

uncompressed_size = 0
for source, name in (
    (code_dir, f"{lambda_name}-lambda.zip"),
    (layer_dir, f"{lambda_name}-dependencies.zip"),
):
    path = build_dir / name
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for file in sorted(source.rglob("*")):
            relative = file.relative_to(source)
            # Keep only the offline Gmail API schema used to build the client.
            if (
                relative.is_relative_to(discovery_documents)
                and relative.suffix == ".json"
                and relative != gmail_document
            ):
                continue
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

mv "$BUILD_DIR/$NAME-lambda.zip" "$BUILD_DIR/$NAME-dependencies.zip" "$RUNNER_TEMP/"
echo "Linux $NAME function and dependency layer ZIPs built and checked."
