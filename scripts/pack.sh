#!/usr/bin/env bash
# The archive a new owner downloads: only what is named here, so nothing that merely lies in this folder gets out.
# Usage: pack.sh <aegia.tar.gz>
set -euo pipefail
out=$(realpath -m "$1")
cd "$(dirname "${BASH_SOURCE[0]}")/.."
git ls-files -z --cached --others --exclude-standard -- ':(glob)*.py' plugin.yaml pyproject.toml LICENSE README.md \
    chat core hooks install locales requirements |
    while IFS= read -r -d '' file; do [[ ! -f $file ]] || printf '%s\0' "$file"; done |
    LC_ALL=C sort -z | tar --null --no-recursion -T - --transform 's,^,aegia/,' --owner=0 --group=0 --numeric-owner --mtime=@0 -czf "$out"
echo "$out"
