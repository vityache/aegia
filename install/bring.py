"""Brings Hermes into ``~/.aegia``, builds the one environment, then opens the setup page.

The same on Linux, on a Mac and on Windows. ``install.sh`` or the Windows installer has put
Aegia's own files and ``uv`` in place and runs this with a bare Python: only the standard
library is here. In the Windows installer's window the words belong to the window, and this
prints marks for it: ``@step 2``, ``@part 40``, ``@stop space``, ``@done``.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time
import tomllib
import urllib.error
import urllib.request

HOME = Path.home() / ".aegia"
SOURCE, HERMES, VENV = HOME / "aegia-source", HOME / "hermes-source", HOME / "venv"
WINDOWS = sys.platform == "win32"
PYTHON = VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")
WINDOW = os.environ.get("AEGIA_SETUP_WINDOW") == "1"
LOG = HOME / "setup.log"
ROOM = 4_000_000_000
SAY = {
    "ru": {"2": "2/3 Скачиваю Гермес, на котором она работает…", "3": "3/3 Собираю. Обычно это несколько минут…",
           "space": "Нужно около 4 ГБ свободного места в домашней папке.",
           "net": "Не получилось скачать. Проверьте интернет и запустите ту же команду ещё раз: она продолжит с этого места.",
           "build": "Сборка остановилась. Причина записана в файле {log}. Запустите ту же команду ещё раз."},
    "es": {"2": "2/3 Descargando Hermes, la base de Aegia…", "3": "3/3 Preparando. Suele tardar unos minutos…",
           "space": "Se necesitan unos 4 GB libres en su carpeta personal.",
           "net": "No se pudo descargar. Compruebe Internet y ejecute el mismo comando otra vez: seguirá desde aquí.",
           "build": "La preparación se detuvo. El motivo está en el archivo {log}. Ejecute el mismo comando otra vez."},
    "en": {"2": "2/3 Downloading Hermes, which she runs on…", "3": "3/3 Putting it together. This usually takes a few minutes…",
           "space": "About 4 GB of free space is needed in your home folder.",
           "net": "The download did not work. Check the internet and run the same command again: it will go on from here.",
           "build": "Putting it together stopped. The reason is in the file {log}. Run the same command again."}}


class Stop(Exception):
    """args: what stood in the way."""


def say(kind, what):
    if WINDOW:
        print(f"@{kind} {what}", flush=True)
    elif kind in ("step", "stop"):
        spoken = next((os.environ[name] for name in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(name)), "en")[:2]
        print(SAY.get(spoken, SAY["en"])[what].format(log=LOG), file=sys.stderr if kind == "stop" else sys.stdout, flush=True)


def fetch(address, target, sha256=None):
    """The whole file or none of it. A local path is accepted for rehearsals."""
    if not address.startswith("https://"):
        shutil.copyfile(address, target)
        return
    part = target.with_name(target.name + ".part")
    for attempt in range(4):
        try:
            _fetch(address, part, sha256)
            os.replace(part, target)
            return
        except (OSError, urllib.error.URLError, ValueError) as exc:
            _note(f"{address}: {type(exc).__name__}: {exc}")
            time.sleep(2 ** attempt)
    raise Stop("net")


def _fetch(address, part, sha256):
    digest, got, told = hashlib.sha256(), 0, -1
    with urllib.request.urlopen(urllib.request.Request(address, headers={"User-Agent": "aegia-setup"}), timeout=60) as answer, part.open("wb") as out:
        whole = int(answer.headers.get("Content-Length") or 0)
        while piece := answer.read(1 << 18):
            out.write(piece)
            digest.update(piece)
            got += len(piece)
            if whole and (now := got * 100 // whole) != told:
                told = now
                say("part", now)
    if whole and got != whole or sha256 and digest.hexdigest() != sha256:
        raise ValueError("the file did not arrive whole")


def unpack(archive, folder):
    """A folder with the archive's contents, complete or not there at all."""
    fresh = folder.with_name(folder.name + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    with tarfile.open(archive) as packed:
        packed.extractall(fresh, filter="data")
    inner = list(fresh.iterdir())
    os.replace(inner[0] if len(inner) == 1 else fresh, folder)
    shutil.rmtree(fresh, ignore_errors=True)
    archive.unlink()


def _note(text):
    with LOG.open("a", encoding="utf-8") as out:
        out.write(text.rstrip() + "\n")


def run(*words, folder=HOME):
    env = {name: value for name, value in os.environ.items() if name not in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")}
    env.setdefault("UV_PYTHON_INSTALL_DIR", str(HOME / "python"))
    env["UV_PROJECT_ENVIRONMENT"] = str(VENV)
    hidden = None
    if WINDOWS:
        # Git unpacks behind a little window of its own, whose Cancel would stop the setup halfway.
        hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
    done = subprocess.run([str(word) for word in words], cwd=folder, env=env, startupinfo=hidden, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        _note(f"{' '.join(map(str, words))}\n{done.stdout}\n{done.stderr}")
        raise Stop("net" if any(word in done.stderr for word in ("Failed to fetch", "Failed to download", "dns error", "error sending request")) else "build")


def bring_bash():
    """Hermes runs commands in bash. On Windows it comes from the build of Git that Hermes itself has pinned."""
    folder = HOME / "git"
    if (folder / "bin/bash.exe").exists():
        return
    pin = json.loads((HERMES / "pm/lock.json").read_text(encoding="utf-8"))["packages"]["git"]["artifacts"]["win32-x64"]
    packed, fresh = HOME / "git-setup.exe", HOME / "git.new"
    fetch(pin["url"], packed, pin["sha256"])
    shutil.rmtree(fresh, ignore_errors=True)
    run(packed, f"-o{fresh.name}", "-y")
    if not (fresh / "bin/bash.exe").exists():
        raise Stop("build")
    os.replace(fresh, folder)
    packed.unlink()


def main():
    uv = os.environ["AEGIA_SETUP_UV"]
    if not VENV.exists() and shutil.disk_usage(HOME).free < ROOM:
        raise Stop("space")
    pins = tomllib.loads((SOURCE / "requirements/hermes.toml").read_text(encoding="utf-8"))
    say("step", "2")
    if not HERMES.exists():
        archive = HOME / "hermes-source.tar.gz"
        fetch(os.environ.get("AEGIA_HERMES_ARCHIVE") or f"https://github.com/NousResearch/hermes-agent/archive/{pins['commit']}.tar.gz", archive)
        unpack(archive, HERMES)
    if WINDOWS:
        bring_bash()
    say("step", "3")
    if not PYTHON.exists():
        run(uv, "venv", "--quiet", "--python", pins["python"], VENV)
    run(uv, "sync", "--quiet", "--locked", "--no-dev", *(word for extra in pins["extras"] for word in ("--extra", extra)),
        "--python", PYTHON, folder=HERMES)
    # From inside the folder: uv takes a path with a space, as in "John Smith", for two files here.
    run(uv, "pip", "install", "--quiet", "--python", PYTHON, "--overrides", "requirements/hermes-overrides.txt", ".", folder=SOURCE)


def follow():
    """The setup page, from the environment that has just been built."""
    command = [str(PYTHON), "-X", "utf8", "-m", "aegia_plugin.install"]
    os.chdir(Path.home())
    os.environ.pop("VIRTUAL_ENV", None)
    if WINDOWS:
        # Without these a program started with no console writes to nobody, and the window would never hear of the page.
        return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
    os.execv(command[0], command)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Stop as stop:
        say("stop", stop.args[0])
        sys.exit(1)
    except OSError as exc:
        _note(f"{type(exc).__name__}: {exc}")
        say("stop", "build")
        sys.exit(1)
    sys.exit(follow())
