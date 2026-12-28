"""``python -m aegia_plugin.install``: the setup page until Aegia works, and her settings page from then on.

--link    print the address of the settings page and open nothing
--remove  open it where she is removed
--installer  said by the installer: an Aegia who is here and well only shows herself
--start   start the version this program belongs to, and nothing else
"""

import asyncio
import getpass
import os
from pathlib import Path
import socket
import subprocess
import sys

from ..core import desktop


def show(url, port, say):
    if os.environ.get("SSH_CONNECTION"):
        print(say("terminal_ssh", command=f"ssh -L {port}:127.0.0.1:{port} {getpass.getuser()}@{socket.gethostname()}"))
    elif sys.platform != "linux" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        desktop.show(url)
    print(say("terminal_open"), url, sep="\n", flush=True)


def leave_the_window():
    print("@done 1", flush=True)
    # The window closes its end; what is printed later has nowhere to go.
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)


async def tell_the_window(setup):
    while not setup.done:
        await asyncio.sleep(0.5)
    leave_the_window()


def through_the_link(home):
    """Started by the icon, this program stands on the link that an update turns. It goes on from the version's own folder."""
    from . import settings

    python = settings.real(home)
    if Path(sys.prefix) == python.parents[1]:
        return
    command = [str(python), "-X", "utf8", "-m", "aegia_plugin.install", *sys.argv[1:]]
    if sys.platform != "win32":
        os.execv(command[0], command)
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    sys.exit(0)


def _has_chat(home):
    from ..core.channels import CHAT
    from . import home as homes

    return CHAT in homes.read_config(home)["platforms"]


def installed(home, place, say, local):
    from . import home as homes, page, services, settings, versions

    now, own = versions.current(home), versions.mine()
    if "--start" in sys.argv:
        homes.catch_up(home)
        try:
            services.start(place)
        except services.NotStarted as exc:
            print(*exc.args)
            return 1
        desktop.add_program(home)
        return 0
    window, quiet = os.environ.get("AEGIA_SETUP_WINDOW") == "1", "--link" in sys.argv
    newer = own and (now is None or versions.order(own) > versions.order(now))
    if not newer:
        through_the_link(home)

    def opened(url, port):
        if quiet or window:
            print(url, flush=True)
            if window and not quiet:
                desktop.show(url)
                leave_the_window()
            else:
                os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        else:
            show(url, port, say)

    if "--installer" in sys.argv and not newer and _has_chat(home):
        from ..chat import address

        try:
            opened(address(place.chat_port, (home / ".secrets/chat.key").read_text().strip()), place.chat_port)
            return 0
        except (OSError, ValueError, LookupError):
            pass  # she does not answer: the settings say so and help
    ending = "#remove" if "--remove" in sys.argv else ""
    if (url := settings.running(home)) and not newer:
        opened(url + ending, url.split(":")[2].split("/")[0])
        return 0

    async def serve():
        await asyncio.to_thread(versions.settle, place) if now else None
        here = settings.Settings(place, **local)

        def ready(url):
            settings.remember(home, url)
            opened(url + ending, here.port)

        if newer:
            here.begin(*await here.works_of_installer())
        await page.serve(here, ready)

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass
    finally:
        if settings.running(home, os.getpid()):
            (home / settings.PAGE).unlink(missing_ok=True)
    return 0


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
    local = {name: os.environ[f"AEGIA_SETUP_{name.upper()}"] for name in ("telegram", "openrouter", "managed", "sign_in", "openai", "nous", "direct")
             if os.environ.get(f"AEGIA_SETUP_{name.upper()}", "").startswith("http://127.0.0.1:")}  # rehearsals only
    if homes.state(home) == "ready":
        if place := homes.Place.load(home):
            return installed(home, place, say, {name: value for name, value in local.items() if name in ("managed", "sign_in")})
        print(say("terminal_ready", home=home))
        return 3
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
