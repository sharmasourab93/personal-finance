#!/usr/bin/env bash
# Run from the repository root with the environment supplied by the Lambda workflow.
set -euo pipefail
PACKAGE_DIR="$(mktemp -d "$RUNNER_TEMP/book-keeper-package.XXXXXX")"
ARCHIVE="$GITHUB_WORKSPACE/tmp/lambda-deployment/book-keeper-lambda.zip"
mkdir -p "$(dirname "$ARCHIVE")"
python -m pip install --disable-pip-version-check --quiet --no-compile --only-binary=:all: \
  --implementation cp --python-version 3.14 \
  --platform manylinux_2_34_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
  --target "$PACKAGE_DIR" -r book_keeper/requirements.txt \
  >"$RUNNER_TEMP/lambda-build.log" 2>&1 || {
    echo "::error::Linux dependency installation failed. No artifact will be deployed."
    exit 1
  }
# Copy application Python files only; config files and PDFs stay out of the ZIP.
(
  cd book_keeper
  find . -type d \( -name tests -o -name __pycache__ -o -name .venv -o -name venv -o -name .git \) -prune \
    -o -type f -name '*.py' -exec cp --parents -t "$PACKAGE_DIR/" -- {} +
)
[[ -z "$(find "$PACKAGE_DIR" -type f \( -name config.json -o -iname '*.pdf' \) -print -quit)" ]]
(( $(du -sb "$PACKAGE_DIR" | cut -f1) <= 250 * 1024 * 1024 ))
(cd "$PACKAGE_DIR" && zip -qr "$ARCHIVE" . -x '*/__pycache__/*' '*.pyc' '*.pyo' '*.pyd' '*.exe')
unzip -tq "$ARCHIVE" >/dev/null
echo "Linux Lambda ZIP built and checked; private inputs excluded."
