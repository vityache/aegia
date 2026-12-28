#!/usr/bin/env bash
# Everything the tests need, in one folder: the pinned Hermes and an environment with it and this copy of Aegia.
# Usage: prepare_dev.sh [folder]   (.dev by default). Needs git and uv; ~/.hermes and ~/.aegia are not touched.
# AEGIA_HERMES_SOURCE=<a Hermes checkout that has the pinned commit> spares the download.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
to=$(realpath -m "${1:-.dev}")
pin() { sed -n "s/^$1 = \"\(.*\)\"/\1/p" requirements/hermes.toml; }
extras=$(sed -n 's/^extras = \[\(.*\)\]/\1/p' requirements/hermes.toml | tr -d '" ')
mkdir -p "$to"
if [[ ! -d $to/hermes/.git ]]; then
    git init -q "$to/hermes"
    git -C "$to/hermes" remote add origin "${AEGIA_HERMES_SOURCE:-$(pin source)}"
fi
# One commit is enough and takes seconds; the whole history does not.
git -C "$to/hermes" fetch -q --depth 1 origin "$(pin commit)"
git -C "$to/hermes" checkout -q --detach FETCH_HEAD
[[ -x $to/venv/bin/python ]] || uv venv -q --python "$(pin python)" "$to/venv"
uv pip install -q --python "$to/venv/bin/python" --overrides requirements/hermes-overrides.txt \
    -e "$to/hermes[$extras]" -e ".[test]"
echo "Ready. Tests: scripts/test.sh --candidate-venv $to/venv"
