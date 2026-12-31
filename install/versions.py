"""Updating, going back and removing. What changes is one link and a copy of the owner's data; see ``bring.py`` for the folders.

A new version is built while the old one works. Then she is stopped, her data is copied, the link is
turned and she is started. If she does not come up, the link and the data go back by themselves.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from ..core import desktop
from . import bring, keeper, services

SITE = "https://aegia.dev"
STATE = "state.json"
NUMBER = re.compile(r"\d{1,4}(\.\d{1,4}){1,3}")
SAVED = "saved-"
ASIDE = "aside-"
# These are the program, or can be made again: everything else in her folder is the owner's.
PROGRAM = ("versions", "venv", "python", "uv-cache", "bin", "git", "aegia-source", "libraries", "setup.log", "setup-window.log", "aegia.ico")
PASSING = ("logs", "cache", "audio_cache", "image_cache", "models_dev_cache.json", "gateway.lock", "gateway.pid",
           "gateway_state.json", "keeper.state", "keeper.stop", "settings-page.json")
COPIES = ("backups", "saved")  # already copies: not copied again, not removed with the program


class Trouble(Exception):
    """args: a key in words.yaml."""


def order(number):
    return tuple(int(part) for part in number.split("."))


def root(home, name):
    return home / "versions" / name


def current(home):
    """The number of the version everything starts from, or nothing when the program has been removed."""
    try:
        name = Path(os.readlink(home / "venv")).parent.name
    except OSError:
        return None
    return name if whole(home, name) else None


def mine():
    """The number of the version this very program belongs to."""
    name = Path(sys.prefix).resolve().parent.name
    return name if NUMBER.fullmatch(name) else None


def whole(home, name):
    return bool(name and NUMBER.fullmatch(name)) and (root(home, name) / bring.BUILT).exists()


def state(home):
    """previous: the number to go back to, saved: the copy of the data made before leaving it, trying: a change not finished yet."""
    try:
        return json.loads((home / "versions" / STATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _note(home, **said):
    path = home / "versions" / STATE
    fresh = path.with_name(STATE + ".new")
    fresh.write_text(json.dumps(said), encoding="utf-8")
    os.replace(fresh, path)


def previous(home):
    name = state(home).get("previous")
    return name if whole(home, name) and name != current(home) else None


def _hermes(home, name):
    return json.loads((root(home, name) / bring.BUILT).read_text(encoding="utf-8"))["hermes"]


def _driver(home, name):
    """The folder of the program that reads windows. Versions before 0.1.4 had none."""
    said = json.loads((root(home, name) / bring.BUILT).read_text(encoding="utf-8")).get("driver")
    return said.split("/")[0] if said else None


def forgets(home):
    """Whether going back leaves behind what happened since: an older Hermes does not read the data of a newer one."""
    name, now = previous(home), current(home)
    return bool(name and now) and order(name) < order(now) and _hermes(home, name) != _hermes(home, now)


# --- The owner's data


def _data(home):
    return [path for path in home.iterdir() if path.name not in PROGRAM + PASSING + COPIES and not path.name.endswith((".lock", ".sock", ".new"))]


def _special(folder, names):
    """Sockets and pipes cannot be copied and mean nothing later."""
    return [name for name in names if not (path := Path(folder, name)).is_symlink() and not path.is_file() and not path.is_dir()]


def _copy(items, target):
    target.mkdir(mode=0o700, parents=True)
    for item in items:
        if item.is_dir() and not item.is_symlink():
            shutil.copytree(item, target / item.name, symlinks=True, ignore=_special)
        elif item.is_symlink() or item.is_file():
            shutil.copy2(item, target / item.name, follow_symlinks=False)


def _size(items):
    files = (path for item in items for path in ([item] if not item.is_dir() else item.rglob("*")))
    return sum(path.lstat().st_size for path in files)


def save(home, name):
    """Aegia is stopped. A copy is named only when it is whole."""
    items = _data(home)
    if shutil.disk_usage(home).free < _size(items) + 200_000_000:
        raise Trouble("update_space")
    kept = home / "versions" / f"{SAVED}{name}-{time.strftime('%Y%m%d-%H%M%S')}"
    fresh = kept.with_name(kept.name + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    _copy(items, fresh)
    os.replace(fresh, kept)
    return kept.name


def bring_back(home, saved):
    """The data as it was. What stands now is put aside, not thrown away."""
    aside = home / "versions" / f"{ASIDE}{time.strftime('%Y%m%d-%H%M%S')}"
    aside.mkdir(mode=0o700)
    for item in _data(home):
        os.replace(item, aside / item.name)
    kept = home / "versions" / saved
    for item in kept.iterdir():
        _put(item, home / item.name)
    return aside


def _put(item, target):
    if item.is_dir() and not item.is_symlink():
        shutil.copytree(item, target, symlinks=True, dirs_exist_ok=True)
    else:
        shutil.copy2(item, target, follow_symlinks=False)


# --- Changing the version


def start(home):
    """The version itself writes how it is started, so a newer one may do it in a new way."""
    program = bring.python(root(home, current(home)))
    done = subprocess.run([str(program), "-X", "utf8", "-m", "aegia_plugin.install", "--start"], cwd=home, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=keeper.NO_WINDOW)
    if done.returncode:
        raise services.NotStarted("", str(home / "logs"))


def go(place, name):
    """From the current version to *name*. Returns to where it was if she does not start."""
    home, before, was = place.home, current(place.home), state(place.home)
    data = was["saved"] if name == previous(home) and forgets(home) else None
    services.stop(place)
    try:
        saved = save(home, before)
    except BaseException:
        start(home)
        raise
    _note(home, previous=before, saved=saved, trying=name, was=was)
    if data:
        bring_back(home, data)
    bring_link(home, name)
    try:
        start(home)
    except services.NotStarted:
        undo(place)
        raise Trouble("update_undone") from None
    _note(home, previous=before, saved=saved, at=time.time())
    tidy(home)


def bring_link(home, name):
    if home != bring.HOME:
        raise ValueError(home)
    bring.turn(root(home, name))


def undo(place):
    """The change did not work out, or the computer was switched off in the middle of it."""
    home, said = place.home, state(place.home)
    services.stop(place)
    bring_back(home, said["saved"])
    bring_link(home, said["previous"])
    _note(home, **said.get("was", {}))
    start(home)


def settle(place):
    """An unfinished change is finished one way or the other. Returns whether there was one."""
    home, said = place.home, state(place.home)
    if not said.get("trying"):
        return False
    if current(home) == said["trying"] and services.running(place):
        _note(home, previous=said["previous"], saved=said["saved"], at=time.time())
    else:
        undo(place)
    return True


def tidy(home):
    """The version that works and the one before it stay, with the copy of the data between them."""
    said, versions = state(home), home / "versions"
    keep = {current(home), said.get("previous"), mine(), said.get("saved")}
    keep |= {find(home, name) for name in list(keep) if whole(home, name) for find in (_hermes, _driver)}
    asides = sorted(path.name for path in versions.glob(ASIDE + "*"))
    keep |= set(asides[-1:])
    for path in versions.iterdir():
        if path.is_dir() and path.name not in keep and (NUMBER.fullmatch(path.name) or path.name.startswith(("hermes-", bring.DRIVER + "-", SAVED, ASIDE))):
            shutil.rmtree(path, ignore_errors=True)


def build(home, name, told):
    """The downloaded version builds itself; ``told`` hears ("step", "2"), ("part", 40)."""
    source = root(home, name) / "aegia-source"
    uv = home / "bin" / ("uv.exe" if bring.WINDOWS else "uv")
    pins = bring.tomllib.loads((source / "requirements/hermes.toml").read_text(encoding="utf-8"))
    reason, env = "build", {**bring.own(os.environ), "AEGIA_SETUP_UV": str(uv), "AEGIA_SETUP_WINDOW": "1"}
    process = subprocess.Popen(
        [str(uv), "run", "--quiet", "--no-project", "--no-config", "--python", pins["python"], str(source / "install/bring.py"), "--build"],
        cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
        errors="replace", creationflags=keeper.NO_WINDOW)
    with process:
        for line in process.stdout:
            kind, _, value = line.strip().removeprefix("@").partition(" ")
            if kind == "stop":
                reason = value
            elif kind in ("step", "part"):
                told(kind, int(value))
    if process.returncode or not whole(home, name):
        raise Trouble("update_" + reason if reason in ("net", "space") else "update_build")


def fetch(home, offer):
    """The files of an offered version, checked against the site's own number."""
    folder = root(home, offer["version"])
    if whole(home, offer["version"]):
        return
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    archive, source = folder / "aegia.tar.gz", folder / "aegia-source"
    shutil.rmtree(source, ignore_errors=True)
    try:
        bring.fetch(offer["archive"], archive, offer["sha256"])
    except bring.Stop:
        raise Trouble("update_net") from None
    bring.unpack(archive, source)
    if bring.number(source) != offer["version"]:
        raise Trouble("update_build")


# --- Removing


def _things(home, data):
    """What is hers in the folder. Without *data* the owner's part stays."""
    return [path for path in home.iterdir() if data or path.name in PROGRAM + PASSING]


def remove(place, data):
    """Stop her, take away what starts her, and leave the folder to a helper: this very program lies in it."""
    home = place.home
    if home != bring.HOME or not (home / "place.json").exists():
        raise ValueError(home)
    services.remove(place)
    desktop.remove_program(home)
    if not data:
        # She may be brought back later by the same installer; what was saved before an update is the owner's too.
        for path in (home / "versions").iterdir():
            if path.name.startswith((SAVED, ASIDE)) and not path.name.endswith(".new"):
                (home / "saved").mkdir(mode=0o700, exist_ok=True)
                os.replace(path, home / "saved" / path.name)
    link = home / "venv"
    if bring.WINDOWS and os.path.lexists(link):
        os.rmdir(link)  # a careless deletion could follow it


def sweep(home, data):
    """Start the helper. It waits until this program has ended."""
    things = [str(home)] if data else [str(path) for path in _things(home, data)]
    if bring.WINDOWS:
        script = ("$gone = $env:AEGIA_GONE -split '\\|'; Wait-Process -Id $env:AEGIA_PID -Timeout 120 -ErrorAction SilentlyContinue; "
                  "foreach ($try in 1..30) { "
                  # A page of hers still open in the browser keeps a program running, and a running program cannot be deleted here.
                  "Get-Process | Where-Object { $path = $_.Path; $path -and ($gone | Where-Object { "
                  "$path.StartsWith($_ + '\\', [StringComparison]::OrdinalIgnoreCase) }) } | Stop-Process -Force -ErrorAction SilentlyContinue; "
                  "foreach ($one in $gone) { if (Test-Path -LiteralPath $one) { "
                  "Remove-Item -LiteralPath $one -Recurse -Force -ErrorAction SilentlyContinue } }; "
                  "if (-not ($gone | Where-Object { Test-Path -LiteralPath $_ })) { break }; Start-Sleep -Seconds 1 }")
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], cwd=home.parent, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=keeper.NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                         env={**os.environ, "AEGIA_GONE": "|".join(things), "AEGIA_PID": str(os.getpid())})  # no name may hold a "|" there
        return
    script = 'waits=$1; shift; while kill -0 "$waits" 2>/dev/null; do sleep 0.2; done; rm -rf -- "$@"'
    subprocess.Popen(["sh", "-c", script, "aegia", str(os.getpid()), *things], cwd=home.parent, start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
