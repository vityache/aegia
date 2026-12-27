"""``python -m aegia_plugin.install``: open the setup page and wait until Aegia works."""

import asyncio
import getpass
import os
from pathlib import Path
import socket
import sys

from ..core import desktop


def show(url, port, say):
    if os.environ.get("SSH_CONNECTION"):
        print(say("terminal_ssh", command=f"ssh -L {port}:127.0.0.1:{port} {getpass.getuser()}@{socket.gethostname()}"))
    elif sys.platform != "linux" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        desktop.show(url)
    print(say("terminal_open"), url, sep="\n", flush=True)


async def tell_the_window(setup):
    while not setup.done:
        await asyncio.sleep(0.5)
    print("@done 1", flush=True)
    # The window closes its end; what is printed later has nowhere to go.
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)


def main():
    os.umask(0o077)
    home = Path.home() / ".aegia"
    # Hermes fixes its home and its habit of installing things when it is first imported.
    os.environ.update(HERMES_HOME=str(home), HERMES_DISABLE_LAZY_INSTALLS="1")
    os.environ.pop("HERMES_LANGUAGE", None)
    from . import home as homes, page, words

    # The variables themselves: Python forgets a language the system has no locale for.
    spoken = next((os.environ[name] for name in ("AEGIA_SETUP_LANG", "LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(name)), "")
    say = words.speaker(words.preferred(spoken.split(".")[0].replace("_", "-")))
    if homes.state(home) == "ready":
        print(say("terminal_ready", home=home))
        return 3
    local = {name: os.environ[f"AEGIA_SETUP_{name.upper()}"] for name in ("telegram", "openrouter", "managed", "sign_in", "openai", "nous", "direct")
             if os.environ.get(f"AEGIA_SETUP_{name.upper()}", "").startswith("http://127.0.0.1:")}  # rehearsals only
    setup = page.Setup(home, Path.home() / ".hermes", **local)
    window = os.environ.get("AEGIA_SETUP_WINDOW") == "1"

    async def serve():
        # The installer's window goes away as soon as Aegia works, the page itself stays while it is read.
        told = asyncio.create_task(tell_the_window(setup)) if window else None
        await page.serve(setup, lambda url: show(url, setup.port, say))
        if told:
            told.cancel()

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass
    if not setup.done:
        print(say("terminal_left"))
    else:
        print(say("terminal_done"))
        if setup.chat:
            print(say("terminal_chat"))
        if setup.telegram_on:
            print(f"Telegram: https://t.me/{setup.bot}")
    return 0 if setup.done else 1


sys.exit(main())
