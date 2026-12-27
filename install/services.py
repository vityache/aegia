"""Two user services: the local door to the model, which keeps the ceiling, and the gateway Aegia talks through."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import yaml

from . import keeper
from .home import OPENROUTER

# A rehearsal may ask for the way of a Mac and Windows here.
SYSTEMD = sys.platform == "linux" and os.environ.get("AEGIA_SETUP_KEEPER") != "1"

GATEWAY = "aegia-gateway.service"
ADAPTER = "aegia-budget-adapter.service"
ADAPTER_UNIT = """[Unit]
Description=Aegia model access
After=network-online.target
Wants=network-online.target

[Service]
Type=exec
WorkingDirectory=%h/.aegia
LoadCredential=adapter-key:%h/.aegia/.secrets/adapter.key
{credential}ExecStart=/usr/bin/env -i HOME=%h PATH=/usr/bin:/bin HERMES_HOME=%h/.aegia PYTHONDONTWRITEBYTECODE=1 CREDENTIALS_DIRECTORY=${{CREDENTIALS_DIRECTORY}} %h/.aegia/venv/bin/python -m aegia_plugin.core.budget_adapter --port {port}{more}
Restart=on-failure
RestartSec=5
UMask=0077
"""
GATEWAY_UNIT = """[Unit]
Description=Aegia
After=network-online.target aegia-budget-adapter.service
Wants=network-online.target
Requires=aegia-budget-adapter.service

[Service]
Type=exec
WorkingDirectory=%h/.aegia
ExecStartPre=/usr/bin/env curl --noproxy '*' --silent --show-error --fail --max-time 2 --retry 20 --retry-connrefused --retry-delay 1 http://127.0.0.1:{port}/health
ExecStart=/usr/bin/env -i HOME=%h PATH=%h/.aegia/venv/bin:%h/.aegia/bin:/usr/local/bin:/usr/bin:/bin:%h/.local/bin LANG=C.UTF-8 HERMES_HOME=%h/.aegia HERMES_SUPERVISED_CHILD=1 HERMES_GATEWAY_EXTERNAL_SUPERVISOR=1 HERMES_DISABLE_LAZY_INSTALLS=1 DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus HERMES_NEMO_RELAY_PLUGINS_TOML=%h/.aegia/relay-plugins.toml %h/.aegia/venv/bin/hermes gateway run
Restart=on-failure
RestartSec=5
RestartPreventExitStatus=78
KillMode=mixed
TimeoutStopSec=15min
UMask=0077

[Install]
WantedBy=default.target
"""


class NotStarted(RuntimeError):
    """args: the service that did not come up, or the file that tells why."""


def folder():
    return Path.home() / ".config" / "systemd" / "user"


def systemctl(*words, check=True, timeout=120):
    return subprocess.run(["systemctl", "--user", *words], check=check, capture_output=True, text=True, timeout=timeout)


def _settings(place):
    return yaml.safe_load((place.home / "config.yaml").read_text(encoding="utf-8"))


def _access(place):
    """What the door leads to, and its address in a rehearsal."""
    access = _settings(place)["plugins"]["entries"]["aegia"]["settings"]["pilot"].get("plan", "openrouter")
    return access, {"openrouter": "" if place.openrouter == OPENROUTER else place.openrouter, "chatgpt": place.openai,
                    "nous": place.nous}.get(access)


def write(place):
    access, upstream = _access(place)
    credential = "LoadCredential=openrouter.key:%h/.aegia/.secrets/openrouter.key\n" if access == "openrouter" else ""
    more = ("" if access == "openrouter" else f" --access {access}") + (f" --upstream {upstream}" if upstream else "")
    folder().mkdir(parents=True, exist_ok=True)
    (folder() / ADAPTER).write_text(ADAPTER_UNIT.format(port=place.port, more=more, credential=credential))
    (folder() / GATEWAY).write_text(GATEWAY_UNIT.format(port=place.port))


def _connected(place, pid):
    platforms = keeper.gateway_state(place.home, pid).get("platforms", {})
    return all(platforms.get(name, {}).get("state") == "connected" for name in _settings(place)["platforms"])


def _main_pid():
    return int(systemctl("show", GATEWAY, "-p", "MainPID", "--value", check=False).stdout.strip() or 0)


def _until(check, failed, seconds, *why):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        if failed():
            break
        time.sleep(1)
    raise NotStarted(*why)


def _unit_failed(unit):
    return lambda: systemctl("is-failed", unit, check=False).stdout.strip() == "failed"


def running(place):
    """Whether the model can be asked and every channel is connected right now."""
    pid = _main_pid() if SYSTEMD else keeper.state(place.home).get("gateway")
    return bool(pid) and keeper.answers(f"http://127.0.0.1:{place.port}/health/paid") and _connected(place, pid)


def stop(place):
    if SYSTEMD:
        systemctl("stop", GATEWAY, ADAPTER, check=False, timeout=960)  # she may be finishing a long errand
    else:
        keeper.stop(place.home)


def remove(place):
    """Nothing starts her any more."""
    stop(place)
    if not SYSTEMD:
        keeper.forget()
        return
    systemctl("disable", GATEWAY, check=False)
    for name in (GATEWAY, ADAPTER):
        (folder() / name).unlink(missing_ok=True)
    systemctl("daemon-reload", check=False)


def start(place, seconds=120):
    """Start both and wait until the model can be asked and every chosen channel is connected."""
    return _start_units(place, seconds) if SYSTEMD else _start_keeper(place, seconds)


def _start_keeper(place, seconds):
    access, upstream = _access(place)
    keeper.stop(place.home)
    (place.home / keeper.SETTINGS).write_text(json.dumps({"port": place.port, "access": access, "upstream": upstream or ""}), encoding="utf-8")
    keeper.register(place.home)
    why = str(place.home / keeper.LOG)
    try:
        keeper.launch(place.home)
        said = lambda: keeper.state(place.home)
        _until(lambda: keeper.answers(f"http://127.0.0.1:{place.port}/health/paid"), lambda: "door" in said().get("failed", ()), seconds, "", why)
        _until(lambda: _connected(place, said().get("gateway")), lambda: "gateway" in said().get("failed", ()), seconds, "", why)
    except NotStarted:
        keeper.forget()
        keeper.stop(place.home)
        raise


def _start_units(place, seconds):
    write(place)
    systemctl("daemon-reload")
    systemctl("reset-failed", ADAPTER, GATEWAY, check=False)
    systemctl("enable", GATEWAY)
    try:
        # Not --wait: a unit that keeps failing is reported by name below.
        systemctl("restart", ADAPTER, check=False)
        _until(lambda: keeper.answers(f"http://127.0.0.1:{place.port}/health/paid"), _unit_failed(ADAPTER), seconds, ADAPTER)
        systemctl("restart", GATEWAY, check=False)
        _until(lambda: _connected(place, _main_pid()), _unit_failed(GATEWAY), seconds, GATEWAY)
    except NotStarted:
        systemctl("disable", "--now", GATEWAY, check=False)
        systemctl("stop", ADAPTER, check=False)
        raise


def keep_after_logout():
    """Without lingering, systemd stops the owner's services at logout. Returns whether it is on.

    A Mac and Windows stop every program of a person who signs out, and start Aegia again at the next sign-in.
    """
    if not SYSTEMD:
        return True
    try:
        done = subprocess.run(["loginctl", "--no-ask-password", "enable-linger"], capture_output=True, timeout=20)
        return done.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
