"""Brings Hermes into ``~/.aegia``, builds the one environment, then opens the setup page.

The same on Linux, on a Mac and on Windows. ``install.sh`` or the Windows installer has put
Aegia's own files and ``uv`` in place and runs this with a bare Python: only the standard
library is here. In the Windows installer's window the words belong to the window, and this
prints marks for it: ``@step 2``, ``@part 40``, ``@stop space``, ``@done``.

Every version stands whole in ``versions/<number>``, and ``venv`` is a link to the one that
works now. So a new version is built beside the old one, which keeps working, and going back
is turning one link. Hermes lies beside them once for all versions that use the same release.
"""

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import tomllib
import urllib.error
import urllib.request
import zipfile

HOME = Path.home() / ".aegia"
VERSIONS, LINK = HOME / "versions", HOME / "venv"
BUILT = "built.json"  # stands in a version's folder once it is whole
WINDOWS = sys.platform == "win32"
WINDOW = os.environ.get("AEGIA_SETUP_WINDOW") == "1"
LOG = HOME / "setup.log"
ROOM = 4_000_000_000
SAY = {
    "ru": {"2": "2/3 Скачиваю нужные части…", "3": "3/3 Собираю. Обычно это несколько минут…",
           "space": "Нужно около 4 ГБ свободного места в домашней папке.",
           "net": "Не получилось скачать. Проверьте интернет и запустите ту же команду ещё раз: она продолжит с этого места.",
           "build": "Сборка остановилась. Причина записана в файле {log}. Запустите ту же команду ещё раз."},
    "es": {"2": "2/3 Descargando lo necesario…", "3": "3/3 Preparando. Suele tardar unos minutos…",
           "space": "Se necesitan unos 4 GB libres en su carpeta personal.",
           "net": "No se pudo descargar. Compruebe Internet y ejecute el mismo comando otra vez: seguirá desde aquí.",
           "build": "La preparación se detuvo. El motivo está en el archivo {log}. Ejecute el mismo comando otra vez."},
    "en": {"2": "2/3 Downloading what she needs…", "3": "3/3 Putting it together. This usually takes a few minutes…",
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
    if not address.startswith(("https://", "http://127.0.0.1:")):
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
            if attempt < 3:
                time.sleep(_pause(exc, attempt))
    raise Stop("net")


def _pause(exc, attempt):
    """A site that is asked too often names its own pause, or gets a longer one than a broken line does."""
    if getattr(exc, "code", None) not in (429, 503):
        return 2 ** attempt
    asked = exc.headers.get("Retry-After") or ""
    return min(int(asked) if asked.isdecimal() else 10 * 2 ** attempt, 60)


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
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as packed:
            packed.extractall(fresh)
    else:
        with tarfile.open(archive) as packed:
            packed.extractall(fresh, filter="data")
    inner = list(fresh.iterdir())
    os.replace(inner[0] if len(inner) == 1 and inner[0].is_dir() else fresh, folder)
    shutil.rmtree(fresh, ignore_errors=True)
    archive.unlink()


def _note(text):
    with LOG.open("a", encoding="utf-8") as out:
        out.write(text.rstrip() + "\n")


def own(env):
    """uv keeps Python and its store inside Aegia's folder, so nothing is left behind when she is removed."""
    env = {name: value for name, value in env.items() if name not in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")}
    env.setdefault("UV_PYTHON_INSTALL_DIR", str(HOME / "python"))
    env.setdefault("UV_CACHE_DIR", str(HOME / "uv-cache"))
    return env


def run(*words, folder=HOME, **more):
    env = own(os.environ) | more
    hidden = None
    if WINDOWS:
        # Git unpacks behind a little window of its own, whose Cancel would stop the setup halfway.
        hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
    done = subprocess.run([str(word) for word in words], cwd=folder, env=env, startupinfo=hidden, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        _note(f"{' '.join(map(str, words))}\n{done.stdout}\n{done.stderr}")
        raise Stop("net" if any(word in done.stderr for word in ("Failed to fetch", "Failed to download", "dns error", "error sending request")) else "build")


def bring_bash(hermes):
    """Hermes runs commands in bash. On Windows it comes from the build of Git that Hermes itself has pinned."""
    folder = HOME / "git"
    if (folder / "bin/bash.exe").exists():
        return
    pin = json.loads((hermes / "pm/lock.json").read_text(encoding="utf-8"))["packages"]["git"]["artifacts"]["win32-x64"]
    packed, fresh = HOME / "git-setup.exe", HOME / "git.new"
    fetch(pin["url"], packed, pin["sha256"])
    shutil.rmtree(fresh, ignore_errors=True)
    run(packed, f"-o{fresh.name}", "-y")
    if not (fresh / "bin/bash.exe").exists():
        raise Stop("build")
    os.replace(fresh, folder)
    packed.unlink()


DRIVER = "cua-driver"


def bring_driver(hermes):
    """The program that reads windows, in the build Hermes itself has pinned. Returns its place among the versions, or nothing where there is none."""
    pin = json.loads((hermes / "pm/lock.json").read_text(encoding="utf-8"))["packages"][DRIVER]
    machine = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    build = pin["artifacts"].get(f"{sys.platform}-{machine}")
    if build is None or sys.platform == "linux" and platform.libc_ver()[0] != "glibc":
        return None
    folder = VERSIONS / f"{DRIVER}-{pin['version']}"
    # On a Mac the permissions belong to the signed program and not to a bare file beside it.
    inside = {"win32": "cua-driver.exe", "darwin": "CuaDriver.app/Contents/MacOS/cua-driver"}.get(sys.platform, "cua-driver")
    if not folder.exists():
        packed = VERSIONS / f"{DRIVER}.packed"
        fetch(build["url"], packed, build["sha256"])
        unpack(packed, folder)
    if not (folder / inside).is_file():
        raise Stop("build")
    return f"{folder.name}/{inside}"


def python(root):
    return root / "venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def number(source):
    return tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def build(source):
    """Aegia from *source* as a version of her own, beside those already there. Returns its folder."""
    uv, root = os.environ["AEGIA_SETUP_UV"], VERSIONS / number(source)
    if (root / BUILT).exists():
        return root
    if not (root / "venv").exists() and shutil.disk_usage(HOME).free < ROOM:
        raise Stop("space")
    here = root / "aegia-source"
    if source != here:
        shutil.rmtree(here, ignore_errors=True)
        shutil.copytree(source, here)
    pins = tomllib.loads((here / "requirements/hermes.toml").read_text(encoding="utf-8"))
    hermes = VERSIONS / f"hermes-{pins['commit'][:12]}"
    say("step", "2")
    if not hermes.exists():
        archive = VERSIONS / "hermes.tar.gz"
        fetch(os.environ.get("AEGIA_HERMES_ARCHIVE") or f"https://github.com/NousResearch/hermes-agent/archive/{pins['commit']}.tar.gz", archive)
        unpack(archive, hermes)
    if WINDOWS:
        bring_bash(hermes)
    try:
        driver = bring_driver(hermes)
    except Stop:  # she works without it and does not promise it; the next version tries again
        _note("the program that reads windows was not brought")
        driver = None
    say("step", "3")
    if not python(root).exists():
        run(uv, "venv", "--quiet", "--python", pins["python"], root / "venv")
    run(uv, "sync", "--quiet", "--locked", "--no-dev", *(word for extra in pins["extras"] for word in ("--extra", extra)),
        "--python", python(root), folder=hermes, UV_PROJECT_ENVIRONMENT=str(root / "venv"))
    # From inside the folder: uv takes a path with a space, as in "John Smith", for two files here.
    run(uv, "pip", "install", "--quiet", "--python", python(root), "--overrides", "requirements/hermes-overrides.txt", ".", folder=here)
    (root / BUILT).write_text(json.dumps({"hermes": hermes.name, "driver": driver}), encoding="utf-8")
    return root


def turn(root):
    """From now on *root* is the version everything starts from."""
    target = root / "venv"
    if WINDOWS:
        import _winapi

        if os.path.lexists(LINK):
            os.rmdir(LINK)  # a junction goes, what it leads to stays; a real folder is refused
        _winapi.CreateJunction(str(target), str(LINK))
        return
    fresh = LINK.with_name("venv.new")
    fresh.unlink(missing_ok=True)
    fresh.symlink_to(target.relative_to(HOME))
    os.replace(fresh, LINK)


def working():
    """An Aegia that has been set up is here. Changing the version is then a matter of her own settings page."""
    return (HOME / "config.yaml").exists() and not (HOME / ".setup-unfinished").exists()


def main(source):
    VERSIONS.mkdir(exist_ok=True)
    root = build(source)
    if not working():
        turn(root)
    return root


def follow(root):
    """The setup page, from the environment that has just been built."""
    command = [str(python(root)), "-X", "utf8", "-m", "aegia_plugin.install", "--installer"]
    os.chdir(Path.home())
    os.environ.pop("VIRTUAL_ENV", None)
    if WINDOWS:
        # Without these a program started with no console writes to nobody, and the window would never hear of the page.
        return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
    os.execv(command[0], command)


if __name__ == "__main__":
    os.umask(0o077)
    given = Path(__file__).resolve().parents[1]
    try:
        made = main(given)
        if given == HOME / "aegia-source":
            shutil.rmtree(given, ignore_errors=True)  # the next installer brings its own, with nothing of this one mixed in
    except Stop as stop:
        say("stop", stop.args[0])
        sys.exit(1)
    except OSError as exc:
        _note(f"{type(exc).__name__}: {exc}")
        say("stop", "build")
        sys.exit(1)
    sys.exit(0 if "--build" in sys.argv else follow(made))
