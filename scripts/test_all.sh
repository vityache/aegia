#!/usr/bin/env bash
# The whole suite in independent parts, side by side. Each stand part owns its
# port, so parts never share a fake Telegram. Every test runs exactly once.
# AEGIA_STAND_PORTS="8911 8913 ..." lets two runs live side by side.
# AEGIA_CANDIDATE_VENV=<venv> tries another Hermes before it becomes Aegia's own.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
logs="${1:-$(mktemp -d)}"
mkdir -p "$logs"
venv="${AEGIA_CANDIDATE_VENV:-$HOME/.aegia/venv}"
mapfile -t stand < <(grep -lE "test_stand|measure_imports|stand\.run" tests/test_*.py | sort)
mapfile -t plain < <(comm -23 <(ls tests/test_*.py | sort) <(printf '%s\n' "${stand[@]}"))
read -ra ports <<<"${AEGIA_STAND_PORTS:-8787 8791 8793 8795 8797 8807}"
bash scripts/test.sh --candidate-venv "$venv" "${plain[@]}" >"$logs/plain.log" 2>&1 & pids=($!)
# Whole stand scenarios take most of the time: deal them out one by one.
HERMES_HOME="$logs/collect" PYTHONDONTWRITEBYTECODE=1 "$venv/bin/python" -m pytest --co -q \
    -p no:cacheprovider "${stand[@]}" 2>"$logs/collect.err" | grep "::" >"$logs/nodes"
[[ -s "$logs/nodes" ]] || { cat "$logs/collect.err"; echo "Collection failed"; exit 2; }
# The longest scenarios go first, so that no part gets two of them.
slow='native_telegram_menu|pilot_first_request|uses_priced_policy|switches_the_paid_model|uses_local_budget_adapter|pilot_routes_on_native'
{ grep -E "$slow" "$logs/nodes"; grep -vE "$slow" "$logs/nodes"; } >"$logs/dealt"
[[ $(sort "$logs/dealt" | md5sum) == $(sort "$logs/nodes" | md5sum) ]] || { echo "Dealing lost a test"; exit 2; }
for index in "${!ports[@]}"; do
    mapfile -t part < <(awk -v n="${#ports[@]}" -v i="$index" 'NR % n == i' "$logs/dealt")
    AEGIA_STAND_PORT="${ports[index]}" bash scripts/test.sh --candidate-venv "$venv" "${part[@]}" --durations=4 >"$logs/stand-$index.log" 2>&1 & pids+=($!)
done
status=0
for pid in "${pids[@]}"; do wait "$pid" || status=1; done
grep -HE "^(FAILED|ERROR)|[0-9]+ (passed|failed)|^ *FAIL" "$logs"/*.log | sed "s#^$logs/##"
echo "Logs: $logs"
exit "$status"
