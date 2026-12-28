"""Python libraries for the owner's tasks, in an environment of their own.

Neither Aegia's packages nor the system Python are touched. Exact versions and
checksums are settled before the owner is asked, and nothing else can be put
there afterwards. Ready-made wheels only: installing runs no code of the author.
"""

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib

from .profile import home

logger = logging.getLogger(__name__)
# On a Mac /usr/bin/python3 only offers to install the developer tools, and Windows has none.
SYSTEM_PYTHON = "/usr/bin/python3" if sys.platform == "linux" else str(Path(sys.base_prefix) / ("python.exe" if sys.platform == "win32" else "bin/python3"))
# A planted release or an invented name is usually found and withdrawn within days.
MIN_AGE = "7 days"
SOURCE = ("--exclude-newer", MIN_AGE)
WANTED, LOCK = "wanted.json", "pylock.toml"
_changing = threading.Lock()
# Runs inside that environment, isolated from the current folder: what can really be imported.
PROBE = """
import importlib, importlib.metadata as meta, json, re, sys
plain = lambda name: re.sub(r"[-_.]+", "-", name).lower()
names = sorted(module for module, owners in meta.packages_distributions().items()
               if sys.argv[1] in map(plain, owners) and module.isidentifier() and not module.startswith("_"))
good, error = [], ""
for name in names:
    try:
        importlib.import_module(name)
        good.append(name)
    except BaseException as exc:
        error = f"{type(exc).__name__}: {exc}"
sys.__stdout__.write("\\n" + json.dumps({"modules": good, "error": error if names and not good else ""}))
"""


@dataclass(frozen=True)
class Plan:
    wanted: tuple
    lock: bytes
    before: bytes
    packages: dict
    added: dict  # new or changed: {name: version}
    gone: tuple
    size: int  # bytes to download


def uv(*words, seconds=240):
    """uv in its own environment, without the profile's secrets."""
    program = shutil.which("uv")
    if program is None:
        return False, "uv не найден"
    return _run([program, *words], seconds)


def _run(command, seconds):
    env = {"HOME": str(Path.home()), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "PYTHONUTF8": "1"}
    # Windows programs do not start without these.
    env.update({name: os.environ[name] for name in ("SYSTEMROOT", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "PATHEXT") if name in os.environ})
    try:
        result = subprocess.run(command, env=env, cwd=Path.home(), capture_output=True, text=True, timeout=seconds)
    except subprocess.TimeoutExpired:
        return False, f"программа {Path(command[0]).name} не уложилась в отведённое время"
    return result.returncode == 0, (result.stdout if result.returncode == 0 else result.stderr or result.stdout)


def plain(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def root():
    return home() / "libraries"


def python():
    return root() / ("env/Scripts/python.exe" if sys.platform == "win32" else "env/bin/python")


def wanted():
    """Names the owner agreed to; what they pull in is not listed."""
    path = root() / WANTED
    return tuple(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else ()


def _locked():
    path = root() / LOCK
    return path.read_bytes() if path.is_file() else b""


def _packages(lock):
    return {row["name"]: row for row in tomllib.loads(lock.decode("utf-8")).get("packages", ())}


def _versions(lock):
    return {name: row["version"] for name, row in _packages(lock).items()}


def installed():
    """{name: version} of the libraries the owner agreed to."""
    versions = _versions(_locked())
    return {name: versions[name] for name in wanted() if name in versions} if python().exists() else {}


def plan(names):
    """(Plan, "") or (None, uv's explanation). Nothing is installed or stored."""
    names, before = tuple(sorted(set(map(plain, names)))), _locked()
    with tempfile.TemporaryDirectory(prefix="aegia-libraries-") as folder:
        request, lock = Path(folder, "wanted.in"), Path(folder, LOCK)
        request.write_text("".join(f"{name}\n" for name in names))
        if before:
            lock.write_bytes(before)  # versions already in use stay as they are
        done, report = uv("pip", "compile", "--no-config", "--quiet", "--no-build", "--no-header", "--python", SYSTEM_PYTHON,
                          *SOURCE, "--format", "pylock.toml", "-o", str(lock), str(request), seconds=90)
        if not done:
            return None, report
        after = lock.read_bytes()
    packages, old = _packages(after), _versions(before)
    versions = {name: row["version"] for name, row in packages.items()}
    added = {name: version for name, version in versions.items() if old.get(name) != version}
    size = sum(wheel.get("size", 0) for name in added for wheel in packages[name].get("wheels", ())[:1])
    return Plan(names, after, before, versions, added, tuple(sorted(set(old) - set(versions))), size), ""


def _sync(lock, *more):
    with tempfile.TemporaryDirectory(prefix="aegia-libraries-") as folder:
        path = Path(folder, LOCK)
        path.write_bytes(lock)
        return uv("pip", "sync", "--no-config", "--quiet", "--no-build", "--allow-empty-requirements", "--preview-features", "pylock",
                  "--python", str(python()), *more, str(path), seconds=600)


def _store(name, data):
    new = root() / f"{name}.new"
    new.write_bytes(data)
    os.replace(new, root() / name)


def probe(name):
    """(modules that import, why none does)."""
    done, report = _run([str(python()), "-I", "-c", PROBE, plain(name)], 90)
    if not done:
        return [], report
    result = json.loads(report.rsplit("\n", 1)[-1])
    return result["modules"], result["error"]


def apply(new, check=None):
    """Exactly what was planned, or what was there before. Returns (error, modules of ``check``)."""
    with _changing:
        if _locked() != new.before:
            return "набор библиотек успел измениться, начни заново", []
        root().mkdir(mode=0o700, exist_ok=True)
        if not python().exists():
            done, report = uv("venv", "--no-config", "--quiet", "--no-project", "--no-python-downloads", "--python", SYSTEM_PYTHON,
                              str(root() / "env"), seconds=60)
            if not done:
                return report, []
        done, error = _sync(new.lock)
        modules, error = ([], error) if not done else probe(check) if check else ([], "")
        if error:
            empty = b'lock-version = "1.0"\ncreated-by = "aegia"\npackages = []\n'
            if not _sync(new.before or empty)[0]:
                logger.warning("Library environment was not returned to its previous state")
            return error, []
        _store(LOCK, new.lock)
        _store(WANTED, json.dumps(new.wanted).encode())
        return "", modules


def repair(name):
    """The very files the owner has already agreed to, put in place anew. Returns why it did not help."""
    with _changing:
        done, error = _sync(_locked(), "--reinstall")
        return probe(name)[1] if done else error


def note():
    """For the system prompt: what is there and how to run it."""
    names = sorted(installed())
    if not names:
        return ""
    return (f"Библиотеки Python, поставленные по кнопке: {', '.join(names[:30])}. "
            f"Скрипты с ними запускай через {python()}, обычный python3 их не видит.")
