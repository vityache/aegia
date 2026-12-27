"""On a Mac and on Windows one process keeps Aegia running, where Linux has systemd.

The system starts it when the owner signs in: launchd from ``~/Library/LaunchAgents``, Windows
from the owner's own Run list, so no administrator is needed. It starts the local door to the
model, then the gateway, starts again whatever has fallen, and stops both in order.
"""

import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

SETTINGS, STATE, STOP = "keeper.json", "keeper.state", "keeper.stop"
LOG = "logs/keeper.log"
LABEL = "dev.aegia.keeper"
WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BAD_SETTINGS = 78  # the gateway's word for "starting me again will not help"
FIRST_PAUSE, LONGEST_PAUSE = 5, 60
CALM = 600  # after ten good minutes a fall counts as the first one again
GRACE = 50  # launchd kills a job that is still stopping after a minute
log = logging.getLogger("aegia.keeper")


def python(home, window=False):
    if WINDOWS:
        return home / "venv/Scripts" / ("pythonw.exe" if window else "python.exe")
    return home / "venv/bin/python"


def environment(home):
    """The owner's own environment without anybody's keys and without another Hermes in it."""
    clean = {name: value for name, value in os.environ.items()
             if not re.match(r"HERMES|AEGIA|PYTHON|VIRTUAL_ENV|CREDENTIALS_DIRECTORY", name, re.I)
             and not re.search(r"KEY|TOKEN|SECRET|PASSW", name, re.I)}
    programs = [str(python(home).parent), str(home / "bin")]
    if MAC:  # launchd knows only the system's own folders
        programs += ["/opt/homebrew/bin", "/usr/local/bin"]
    clean["PATH"] = os.pathsep.join([*programs, clean.get("PATH") or os.defpath])
    clean.update(HERMES_HOME=str(home), PYTHONUTF8="1", PYTHONIOENCODING="utf-8", HERMES_DISABLE_LAZY_INSTALLS="1")
    if WINDOWS:
        clean["HERMES_GIT_BASH_PATH"] = str(home / "git/bin/bash.exe")
    else:
        clean["LANG"] = "C.UTF-8" if not MAC else "en_US.UTF-8"
    return clean


class Child:
    def __init__(self, name, command, env, home):
        self.name, self.command, self.env, self.home = name, [str(word) for word in command], env, home
        self.words = home / "logs" / f"{name}.out"  # what it said on the screen it does not have, since its last start
        self.process, self.since, self.falls, self.again, self.over = None, 0.0, 0, 0.0, None

    @property
    def pid(self):
        return self.process.pid if self.process and self.process.poll() is None else None

    def start(self):
        self.words.parent.mkdir(mode=0o700, exist_ok=True)
        with self.words.open("wb") as out:
            self.process = subprocess.Popen(self.command, env=self.env, cwd=self.home, stdin=subprocess.DEVNULL,
                                            stdout=out, stderr=out, creationflags=NO_WINDOW)
        self.since = time.monotonic()
        log.info("%s started, pid %s", self.name, self.process.pid)

    def look(self):
        """Start it again when it has fallen; a clean end and unusable settings are left alone."""
        if self.over is not None or self.pid:
            return
        now = time.monotonic()
        if self.process is not None and not self.again:
            code = self.process.returncode
            log.warning("%s ended with %s\n%s", self.name, code, self.words.read_text(encoding="utf-8", errors="replace")[-1500:].strip())
            if code in (0, BAD_SETTINGS):
                self.over = code
                return
            self.falls = 1 if now - self.since > CALM else self.falls + 1
            self.again = now + min(FIRST_PAUSE * 2 ** (self.falls - 1), LONGEST_PAUSE)
        if now >= self.again:
            self.again = 0.0
            self.start()

    def stop(self, seconds):
        if not self.pid:
            return
        if WINDOWS:
            _ask_gateway(self.home, self.pid) if self.name == "gateway" else _kill_tree(self.pid)
        else:
            self.process.terminate()
        try:
            self.process.wait(seconds)
        except subprocess.TimeoutExpired:
            log.warning("%s did not stop by itself", self.name)
            _kill_tree(self.process.pid)
            self.process.wait(10)


def _words(process):
    import psutil

    try:
        return process.cmdline()
    except psutil.Error:
        return []


def _kill_tree(pid):
    import psutil

    try:
        top = psutil.Process(pid)
        family = [*top.children(recursive=True), top]
        # The settings page is opened from the chat and may be the one who has asked for this stop.
        pages = [process for process in family[:-1] if "aegia_plugin.install" in _words(process)]
        spared = {process.pid for page in pages for process in (page, *page.children(recursive=True))}
        family = [process for process in family if process.pid not in spared]
    except psutil.NoSuchProcess:
        return
    for process in family:
        try:
            process.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(family, timeout=5)


def _ask_gateway(home, pid):
    """Windows has no signal a program can finish its work on; Hermes looks for this mark instead."""
    from gateway.status import write_planned_stop_marker

    write_planned_stop_marker(gateway_pid(home, pid) or pid)


def _family(pid):
    """The process and those that started it: on Windows python.exe of a venv starts the real one."""
    import psutil

    try:
        process = psutil.Process(pid)
        return [process.pid, *(parent.pid for parent in process.parents())]
    except psutil.Error:
        return []


def gateway_state(home, pid):
    """What the gateway started as *pid* says about itself, not an older one's last words."""
    try:
        state = json.loads((home / "gateway_state.json").read_text(encoding="utf-8"))
        return state if pid and pid in _family(int(state["pid"])) else {}
    except (OSError, ValueError, LookupError, TypeError):
        return {}


def gateway_pid(home, pid):
    return gateway_state(home, pid).get("pid")


def answers(url):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=3) as answer:
            return answer.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _write(path, value):
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(json.dumps(value), encoding="utf-8")
    os.replace(fresh, path)


def state(home):
    """The living keeper's own report, or nothing."""
    import psutil

    try:
        said = json.loads((home / STATE).read_text(encoding="utf-8"))
        # The same number may belong to another program after a restart of the computer.
        return said if abs(psutil.Process(said["pid"]).create_time() - said["since"]) < 2 else {}
    except (OSError, ValueError, LookupError, TypeError, psutil.Error):
        return {}


def keep(home):
    """The process itself."""
    import psutil

    if state(home):
        return 0
    os.umask(0o077)
    (home / "logs").mkdir(mode=0o700, exist_ok=True)
    handler = RotatingFileHandler(home / LOG, maxBytes=500_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(handlers=[handler], level=logging.INFO, format="%(asctime)s %(message)s", force=True)
    (home / STOP).unlink(missing_ok=True)
    own, stopping = {"pid": os.getpid(), "since": psutil.Process().create_time()}, []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(True))
    wish = json.loads((home / SETTINGS).read_text(encoding="utf-8"))
    env = environment(home)
    door = Child("door", [python(home), "-m", "aegia_plugin.core.budget_adapter", "--port", wish["port"], "--access", wish["access"],
                          *(["--upstream", wish["upstream"]] if wish.get("upstream") else [])], env, home)
    gateway = Child("gateway", [python(home), "-m", "hermes_cli.main", "gateway", "run"], {
        **env, "HERMES_SUPERVISED_CHILD": "1", "HERMES_GATEWAY_EXTERNAL_SUPERVISOR": "1",
        "HERMES_NEMO_RELAY_PLUGINS_TOML": str(home / "relay-plugins.toml"), **({"HERMES_GATEWAY_DETACHED": "1"} if WINDOWS else {})}, home)
    health, told = f"http://127.0.0.1:{wish['port']}/health", None
    try:
        while not stopping and not (home / STOP).exists():
            door.look()
            if gateway.process or door.pid and answers(health):
                gateway.look()
            said = {**own, "door": door.pid, "gateway": gateway.pid, "failed": [child.name for child in (door, gateway) if child.over is not None]}
            if said != told:
                _write(home / STATE, said)
                told = said
            time.sleep(1)
    finally:
        gateway.stop(GRACE)
        door.stop(5)
        (home / STATE).unlink(missing_ok=True)
        (home / STOP).unlink(missing_ok=True)
        log.info("stopped")
    return 0


# --- What the system starts at sign-in


def plist():
    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def _launchctl(*words):
    return subprocess.run(["launchctl", *words], capture_output=True, text=True, timeout=60)


def command(home):
    return [str(python(home, window=True)), "-X", "utf8", "-m", "aegia_plugin.install.keeper", str(home)]


def _run_list():
    import winreg

    # Created when missing: in a new account nothing has asked to start at sign-in yet.
    return winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)


def register(home):
    """From now on the system starts the keeper by itself."""
    if MAC:
        import plistlib

        plist().parent.mkdir(parents=True, exist_ok=True)
        plist().write_bytes(plistlib.dumps({
            "Label": LABEL, "ProgramArguments": command(home), "WorkingDirectory": str(home), "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30, "ExitTimeOut": 60, "ProcessType": "Interactive"}))
    elif WINDOWS:
        import winreg

        with _run_list() as key:
            winreg.SetValueEx(key, "Aegia", 0, winreg.REG_SZ, subprocess.list2cmdline(command(home)))


def forget():
    """The system no longer starts it. What runs now is stopped by ``stop``."""
    if MAC:
        plist().unlink(missing_ok=True)
    elif WINDOWS:
        import winreg

        try:
            with _run_list() as key:
                winreg.DeleteValue(key, "Aegia")
        except FileNotFoundError:
            pass


def launch(home):
    if MAC:
        domain = f"gui/{os.getuid()}"
        _launchctl("bootout", f"{domain}/{LABEL}")
        done = _launchctl("bootstrap", domain, str(plist()))
        for _ in range(10):  # launchd may still be putting the previous one away
            if done.returncode == 0:
                break
            time.sleep(1)
            done = _launchctl("bootstrap", domain, str(plist()))
        return
    more = {"creationflags": getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)} if WINDOWS else {
        "start_new_session": True}
    subprocess.Popen(command(home), cwd=home, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **more)


def stop(home, seconds=GRACE + 15):
    """Ask the running keeper to put both away, and wait for it."""
    if not state(home):
        return
    if MAC:
        _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    else:
        (home / STOP).touch()
    deadline = time.monotonic() + seconds
    while state(home) and time.monotonic() < deadline:
        time.sleep(0.5)


if __name__ == "__main__":
    here = Path(sys.argv[1])  # its own path will not do: a Mac may give the folder the link leads to
    os.environ["HERMES_HOME"] = str(here)
    sys.exit(keep(here))
