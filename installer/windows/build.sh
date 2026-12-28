#!/usr/bin/env bash
# Builds Aegia-Setup.exe on Linux: Aegia's archive and uv for Windows inside one small program.
# Usage: build.sh <Aegia-Setup.exe>. The compiler and uv come from PyPI into ~/.cache/aegia-installer.
set -euo pipefail
out=$(realpath -m "$1")
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$here/../..
ZIG=0.17.1
UV=$(sed -n 's/^UV=//p' "$root/scripts/install.sh")
tools=${AEGIA_INSTALLER_TOOLS:-$HOME/.cache/aegia-installer}
[ -x "$tools/zig/bin/python" ] || uv venv --quiet --python 3.14 "$tools/zig"
uv pip install --quiet --python "$tools/zig/bin/python" "ziglang==$ZIG"
[ -f "$tools/uv-$UV/bin/uv.exe" ] || uv pip install --quiet --no-deps --only-binary :all: --python-platform x86_64-pc-windows-msvc \
    --python-version 3.14 --target "$tools/uv-$UV" "uv==$UV"
work=$(mktemp -d)
trap 'rm -r "$work"' EXIT
mkdir -p "$work/inside/bin" "$work/inside/aegia-source"
bash "$root/scripts/pack.sh" "$work/aegia.tar.gz" >/dev/null
tar -xzf "$work/aegia.tar.gz" -C "$work/inside/aegia-source" --strip-components=1
cp "$tools/uv-$UV/bin/uv.exe" "$work/inside/bin/"
(cd "$work/inside" && LC_ALL=C find bin aegia-source -type f | sort | tar --no-recursion -T - --owner=0 --group=0 --numeric-owner --mtime=@0 -czf ../payload.tgz)
cp "$here"/setup.{c,rc,manifest} "$root/install/aegia.ico" "$work/"
cd "$work"
zig() { "$tools/zig/bin/python" -m ziglang "$@"; }
zig rc /:auto-includes gnu /fo setup.res -- setup.rc
zig cc -target x86_64-windows-gnu -municode -Wall -Wextra -Werror -Os -s -Wl,--subsystem,windows setup.c setup.res \
    -lcomctl32 -lshell32 -lole32 -luuid -lgdi32 -luser32 -luxtheme -o Aegia-Setup.exe
mv Aegia-Setup.exe "$out"
echo "$out"
