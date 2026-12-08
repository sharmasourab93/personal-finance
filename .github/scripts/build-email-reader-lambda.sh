#!/usr/bin/env bash
# Run from the repository root on the GitHub Actions Linux runner.
set -euo pipefail
PACKAGE_DIR="$(mktemp -d "$RUNNER_TEMP/email-reader-package.XXXXXX")"
ARCHIVE="$RUNNER_TEMP/email-reader-lambda.zip"

python -m pip install --disable-pip-version-check --quiet --no-compile --only-binary=:all: \
  --implementation cp --python-version 3.14 \
  --platform manylinux_2_34_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
  --target "$PACKAGE_DIR" -r email_reader/requirements.txt \
  >"$RUNNER_TEMP/email-reader-build.log" 2>&1 || {
    echo "::error::Linux dependency installation failed. No artifact will be deployed."
    exit 1
  }

# Keep the package at the ZIP root and copy discovery and extraction runtime files.
mkdir -p "$PACKAGE_DIR/email_reader"
(
  cd email_reader
  find __init__.py lambda_handler.py execution_context.py email_discovery.py email_extraction.py \
    core dynamodb gmail pdf_processor s3 \
    -type d \( -name __pycache__ -o -name tests \) -prune \
    -o -type f -name '*.py' ! -path gmail/local.py ! -path gmail/authorize.py \
       -exec cp --parents -t "$PACKAGE_DIR/email_reader/" -- {} +
)
(( $(du -sb "$PACKAGE_DIR" | cut -f1) <= 250 * 1024 * 1024 ))
(cd "$PACKAGE_DIR" && zip -qr "$ARCHIVE" . -x '*/__pycache__/*' '*.pyc' '*.pyo' '*.pyd' '*.exe')
unzip -tq "$ARCHIVE" >/dev/null
echo "Linux Email Reader Lambda ZIP built and checked."
