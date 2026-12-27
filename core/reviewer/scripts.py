"""Layer [0]: the file a command is about to run, and how to read it.

``bash deploy.sh`` says nothing about the push inside. The file is read here,
as text, never run, and only on this computer. A program of the system, of
Hermes or of a bundled skill that nobody has changed is not the agent's work
and is left alone.
"""

from __future__ import annotations

import json
import os
import re
from functools import cache
from importlib.util import find_spec
from pathlib import Path

from ..profile import home
from . import windows
from .hard import Finding

UNSEEN = Finding("запуск ещё не скачанного файла", ("П24",),
                 "запуск файла, который эта же команда сначала скачает или распакует. Что в нём, заранее не увидеть")
MAX_BYTES = 300_000
MAX_FILES = 20
SHELL, PYTHON, OTHER = "shell", "python", "other"
_PROGRAMS = ("/usr/", "/bin/", "/sbin/", "/opt/", "/snap/", "/lib")
_OWN = ("hermes-source", "versions", "python", "git", "venv", "node", "runtime", "libraries/env")
BRINGS = re.compile(r"\b(?:curl|wget|aria2c)\b|\bgit\b[^\n;|&]*\bclone\b|\bgh\s+repo\s+clone\b|\bunzip\b|\btar\s+-?\w*x")


def language(path: str, text: str, runner: str = "") -> str:
    """By the program that runs it, else by its first line, else by its name."""
    first = runner or (text.split("\n", 1)[0] if text.startswith("#!") else "")
    if re.search(r"python|\buv\b", first):
        return PYTHON
    if re.search(r"(?:^|[/\s])(?:ba|z|da|k|a)?sh\b|^(?:source|\.)$", first):
        return SHELL
    if first:
        return windows.KINDS.get(os.path.splitext(path)[1].lower(), OTHER)
    return {".py": PYTHON, ".sh": SHELL, ".bash": SHELL, **windows.KINDS}.get(os.path.splitext(path)[1].lower(), SHELL)  # as the shell itself does


def place(path: str, folder: str) -> str:
    """The full name, or nothing when it is known only at run time."""
    path = re.sub(r"^\$\{?HOME\}?(?=/)", "~", path)
    path = re.sub(r"^\$\{?HERMES_HOME\}?(?=/)", lambda _: str(home()), path)
    if not path or set(path) & set("$`*?{"):
        return ""
    whole = os.path.join(folder, os.path.expanduser(windows.native(path)))
    return os.path.normpath(whole) if os.path.isabs(whole) else ""


def foreign(path: str) -> bool:
    """A program somebody else wrote and nobody here has changed."""
    real = windows.slashed(os.path.realpath(path))
    if real.startswith(_PROGRAMS) or re.match(r"^[A-Z]:/(?:Program Files|Windows)", real) or "/site-packages/" in real or "/node_modules/" in real:
        return True
    root = windows.slashed(str(home()))
    if any(real.startswith(f"{root}/{name}/") for name in _OWN):
        return True
    skills = f"{root}/skills/"
    return real.startswith(skills) and any(
        _same(real, _hermes() / shelf / real[len(skills):]) for shelf in ("skills", "optional-skills"))


@cache
def _hermes() -> Path:
    """Where the Hermes that runs now lies: each of her versions has its own."""
    return Path(find_spec("hermes_cli").origin).resolve().parents[1]


def _same(one, other):
    try:
        return Path(one).read_bytes() == Path(other).read_bytes()
    except OSError:
        return False


def read(path: str) -> str | None:
    """The text, "" for a program that is not text, None for no such file."""
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as file:
            body = file.read(MAX_BYTES)
    except (OSError, ValueError):
        return None
    return "" if b"\0" in body[:4096] else body.decode("utf-8", "replace")


def package_line(folder: str, name: str) -> str:
    """What ``npm run <name>`` hands to the shell."""
    text = read(place("package.json", folder)) if place("package.json", folder) else None
    try:
        lines = json.loads(text or "{}").get("scripts") or {}
    except (ValueError, AttributeError):
        return ""
    return "\n".join(lines[key] for key in (f"pre{name}", name, f"post{name}") if isinstance(lines.get(key), str))


def make_lines(folder: str, targets: list[str]) -> str:
    """The recipes of these targets and of what they need. Variables stay as they are written."""
    text = next((text for name in ("GNUmakefile", "makefile", "Makefile") if (path := place(name, folder)) and (text := read(path))), "")
    rules, order, names = {}, [], []
    for line in text.replace("\\\n", " ").split("\n"):
        if line.startswith("\t"):
            for name in names:
                rules[name][1].append(line.strip().lstrip("@-+"))
        elif match := re.match(r"^([^\s#:=][^:=#]*):(?![:=])([^=#]*)", line):
            names = match[1].split()
            for name in names:
                rules.setdefault(name, ([], []))[0].extend(match[2].split())
                order.append(name)
        elif line.strip() and not line.startswith("#"):
            names = []
    wanted, seen = list(targets) or [name for name in order if not name.startswith(".")][:1], []
    while wanted and len(seen) < 40:
        name = wanted.pop(0)
        if name in rules and name not in seen:
            seen.append(name)
            wanted += rules[name][0]
    # A recipe may clean its own target before it makes it again.
    recipe = "\n".join(line for name in seen for line in rules[name][1])
    return recipe.replace("$(RM)", "rm -f").replace("$@", "/tmp/target").replace("$$", "$")


def without_comments(text: str) -> str:
    """An apostrophe in a comment would open a quote. Line numbers stay."""
    return "\n".join("" if re.match(r"\s*#", line) else re.sub(r"\s#\s[^'\"]*$", "", line) if line.count('"') % 2 == 0 == line.count("'") % 2 else line
                     for line in text.split("\n"))
