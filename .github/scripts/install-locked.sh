#!/usr/bin/env bash
# Install dependencies in the versions of uv.lock. Run from the repository root.
#   install-locked.sh <group>...          this project with these groups
#   install-locked.sh --constraints FILE  only write the versions, for pip -c
# It fails when uv.lock does not fit pyproject.toml. Then run "uv lock".
set -euo pipefail
python -m pip install --disable-pip-version-check --quiet "uv==0.14.0"
export=(python -m uv export --locked --quiet --no-hashes --no-default-groups)
if [[ "${1:-}" == --constraints ]]; then
  "${export[@]}" --no-emit-project --output-file "${2:?Name the file.}" >/dev/null
  exit 0
fi
FILE="$(mktemp)"
trap 'rm -f "$FILE"' EXIT
"${export[@]}" "${@/#/--group=}" --output-file "$FILE" >/dev/null
python -m pip install --disable-pip-version-check --no-deps -r "$FILE"
