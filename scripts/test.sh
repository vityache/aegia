#!/usr/bin/env bash
# Use only Aegia's own pinned Hermes and test dependencies.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_PY="$HOME/.aegia/venv/bin/python"
if [[ ${1:-} == --candidate-venv ]]; then
    [[ $# -ge 2 && -x "$2/bin/python" ]] || { echo "Supply an isolated candidate venv" >&2; exit 2; }
    ENV_PY="$(realpath "$2")/bin/python"
    shift 2
fi
[ -x "$ENV_PY" ] || { echo "Prepare Aegia's venv first" >&2; exit 2; }
cd "$ROOT"
unset PYTHONPATH
export PYTHONDONTWRITEBYTECODE=1 HERMES_DISABLE_LAZY_INSTALLS=1
"$ENV_PY" - "$ROOT" "$@" <<'PYTHON'
import os
import subprocess
import sys
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory(prefix="aegia-check-") as home:
    env = dict(os.environ, HERMES_HOME=home)
    Path(home, "relay-plugins.toml").write_text(
        "version = 1\n[plugins.policy.defaults]\nallowed = false\n")
    env["HERMES_NEMO_RELAY_PLUGINS_TOML"] = str(Path(home, "relay-plugins.toml"))
    args = sys.argv[2:]
    if args[:1] == ["--review-hermes"]:
        review = Path(args[1]).resolve()
        if not (review / "gateway/run.py").is_file():
            raise SystemExit("Not a Hermes review checkout")
        env["AEGIA_HERMES_REVIEW_CHECKOUT"] = str(review)
        args = args[2:]
    if args[:1] == ["--hermes-tests"]:
        review = Path(env.get("AEGIA_HERMES_REVIEW_CHECKOUT", ""))
        if not (review / "scripts/run_tests.sh").is_file():
            raise SystemExit("Supply --review-hermes CHECKOUT before --hermes-tests")
        env["HOME"] = home
        env["HERMES_PYTHON"] = sys.executable
        result = subprocess.run(["bash", str(review / "scripts/run_tests.sh"), *args[1:]],
                                cwd=review, env=env)
    else:
        test_env = env
        if args[:1] == ["--review-python"]:
            if not env.get("AEGIA_HERMES_REVIEW_CHECKOUT"):
                raise SystemExit("Supply --review-hermes CHECKOUT before --review-python")
            test_env = dict(env, PYTHONPATH=env["AEGIA_HERMES_REVIEW_CHECKOUT"])
            args = args[1:]
        # Explicit files replace the whole suite; options alone still run all of it.
        chosen = [] if any(arg.startswith("tests/") for arg in args) else ["tests"]
        result = subprocess.run([
            sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *chosen, *args
        ], env=test_env)
    # The native Doctor checks discovery, import and registration in isolation.
    doctor = subprocess.run([
        sys.executable, "-c",
        "import sys; from hermes_cli.plugins_cmd import cmd_plugin_doctor; "
        "sys.exit(cmd_plugin_doctor(sys.argv[1], ci=True))", sys.argv[1]
    ], env=env, stdin=subprocess.DEVNULL)
    sys.exit(result.returncode or doctor.returncode)
PYTHON
