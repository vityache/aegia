#!/bin/sh
# Aegia for Linux and for a Mac: brings Hermes and Aegia into ~/.aegia, then opens the setup page in a browser.
# Nothing outside ~/.aegia is written here; the page adds the autostart and an icon at the end.
# Run again, it updates an Aegia that is already here, or brings her back to the data she left.
set -eu
umask 077

SITE=${AEGIA_SITE:-https://aegia.dev}
UV=0.11.29
home=$HOME/.aegia

case ${LC_ALL:-${LC_MESSAGES:-${LANG:-en}}} in ru*) lang=ru ;; es*) lang=es ;; *) lang=en ;; esac

say() {
    case $lang:$1 in
    ru:system) echo "Здесь Эгида пока не работает. Нужен Linux с systemd, Mac с процессором Apple или Windows 10 и новее." ;;
    es:system) echo "Aquí Aegia todavía no funciona. Hace falta Linux con systemd, un Mac con procesador Apple o Windows 10 o posterior." ;;
    *:system) echo "Aegia does not work here yet. She needs Linux with systemd, a Mac with an Apple processor, or Windows 10 or later." ;;
    ru:oldmac) echo "Эгиде нужен Mac с процессором Apple (M1 и новее) и macOS 14 или новее." ;;
    es:oldmac) echo "Aegia necesita un Mac con procesador Apple (M1 o posterior) y macOS 14 o posterior." ;;
    *:oldmac) echo "Aegia needs a Mac with an Apple processor (M1 or later) and macOS 14 or later." ;;
    ru:root) echo "Запустите без sudo: Эгида ставится для вас, а не для всей системы." ;;
    es:root) echo "Ejecútelo sin sudo: Aegia se instala para usted, no para todo el sistema." ;;
    *:root) echo "Run this without sudo: Aegia is installed for you, not for the whole system." ;;
    ru:need) echo "Не хватает программы $2. Поставьте её и запустите ту же команду ещё раз." ;;
    es:need) echo "Falta el programa $2. Instálelo y ejecute el mismo comando otra vez." ;;
    *:need) echo "The program $2 is missing. Install it and run the same command again." ;;
    ru:ready) echo "Эгида уже установлена в $home. Ничего не изменено." ;;
    es:ready) echo "Aegia ya está instalada en $home. No se ha cambiado nada." ;;
    *:ready) echo "Aegia is already installed in $home. Nothing was changed." ;;
    ru:aegia) echo "1/3 Скачиваю Эгиду…" ;;
    es:aegia) echo "1/3 Descargando Aegia…" ;;
    *:aegia) echo "1/3 Downloading Aegia…" ;;
    esac
}
stop() { say "$@" >&2; exit 1; }

# A folder with the archive's contents, complete or not there at all.
unpack() { # <archive or address> <folder>
    rm -rf "$2.new"
    mkdir -p "$2.new"
    case $1 in
    http*) curl --proto '=https' --fail --silent --show-error --location --retry 3 "$1" -o "$2.tar.gz" ;;
    *) cp "$1" "$2.tar.gz" ;;
    esac
    tar -xzf "$2.tar.gz" -C "$2.new" --strip-components=1
    rm -rf "$2.tar.gz" "$2"
    mv "$2.new" "$2"
}

find_uv() {
    uv=$home/bin/uv
    [ -x "$uv" ] && return
    mkdir -p "$home/bin"
    # She updates herself later, so she needs a uv of her own even where there is one already.
    if known=$(command -v uv 2>/dev/null) && cp -L "$known" "$uv" 2>/dev/null && "$uv" --version >/dev/null 2>&1; then return; fi
    rm -f "$uv"
    curl --proto '=https' --fail --silent --show-error --location --retry 3 "https://astral.sh/uv/$UV/install.sh" -o "$home/uv-install.sh"
    UV_UNMANAGED_INSTALL=$home/bin sh "$home/uv-install.sh" >/dev/null
    rm -f "$home/uv-install.sh"
}

fits() {
    case $(uname -s) in
    Linux) command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1 || stop system ;;
    # Not uname -m: a terminal under Rosetta calls every Mac an Intel one.
    Darwin) [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] && [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 14 ] || stop oldmac ;;
    *) stop system ;;
    esac
}

main() {
    [ "$(id -u)" != 0 ] || stop root
    for program in curl tar gzip; do command -v "$program" >/dev/null 2>&1 || stop need "$program"; done
    fits
    # One put together by hand, without the installer, is left alone.
    if [ ! -e "$home/place.json" ] && [ ! -e "$home/.setup-unfinished" ] && { [ -e "$home/config.yaml" ] || [ -e "$home/.env" ] || [ -e "$home/state.db" ]; }; then
        say ready; exit 3
    fi
    mkdir -p "$home"

    say aegia
    find_uv
    unpack "${AEGIA_ARCHIVE:-$SITE/aegia.tar.gz}" "$home/aegia-source"

    export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$home/python}" UV_CACHE_DIR="${UV_CACHE_DIR:-$home/uv-cache}" AEGIA_SETUP_UV="$uv"
    cd "$home"
    exec "$uv" run --quiet --no-project --no-config --python 3.14 "$home/aegia-source/install/bring.py"
}

# The last line: a download cut short runs nothing.
main
