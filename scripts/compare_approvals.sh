#!/usr/bin/env bash
# By default the Hermes installed in ~/.hermes. To measure another version, name its checkout and its interpreter:
#   HERMES_CHECKOUT=<clone at the tag> HERMES_PYTHON=<venv>/bin/python scripts/compare_approvals.sh …
set -euo pipefail

AEGIA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HERMES_CHECKOUT="${HERMES_CHECKOUT:-$HOME/.hermes/hermes-agent}"
ENV_PY="${HERMES_PYTHON:-$(ls -td "$HOME"/.hermes/installs/*/environments/*/venv 2>/dev/null | head -1)/bin/python}"
[ -x "$ENV_PY" ] || { echo "Hermes environment not found: set HERMES_PYTHON" >&2; exit 2; }

AEGIA_PROBE="$AEGIA_ROOT/scripts/compare_approvals.py"
if [ "${1:-}" = "--live" ]; then
    shift
    AEGIA_PROBE="$AEGIA_ROOT/scripts/compare_approvals_live.py"
elif [ "${1:-}" = "--summary" ]; then
    shift
    AEGIA_PROBE="$AEGIA_ROOT/scripts/summarise_approval_comparison.py"
fi

PYTHONPATH="$HERMES_CHECKOUT" PYTHONDONTWRITEBYTECODE=1 \
    "$ENV_PY" "$AEGIA_PROBE" "$@"
