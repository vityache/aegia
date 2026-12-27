"""The settings page of an Aegia that is already here: how she is, what she thinks with, where to talk to her, her version, and goodbye.

It is a program of its own and not a part of the gateway: it stops and starts her, and it opens when she does not answer.
"""

import asyncio
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import time

from aiohttp import ClientError, ClientSession, ClientTimeout

from ..core import direct_plans, limits
from ..core.channels import CHAT
from . import bring, home as homes, keeper, page, services, versions, words
from .page import Trouble

log = logging.getLogger(__name__)
PAGE = "settings-page.json"
IDLE = 150  # a page in a hidden tab asks once a minute
LATEST = "latest.json"


def site():
    said = os.environ.get("AEGIA_SITE", "")
    return said if said.startswith("http://127.0.0.1:") else versions.SITE  # another address is for rehearsals only


async def latest():
    """What the site offers: a number, an archive with its sum, and a few words about what is new."""
    try:
        async with ClientSession(timeout=ClientTimeout(total=20), trust_env=True) as client:
            async with client.get(f"{site()}/{LATEST}") as answer:
                if answer.status != 200:
                    raise ValueError(answer.status)
                said = await answer.json(content_type=None)
        number, sum_, news = said["version"], said["sha256"], said.get("news") or {}
        if not versions.NUMBER.fullmatch(number) or len(bytes.fromhex(sum_)) != 32 or not isinstance(news, dict):
            raise ValueError("shape")
        return {"version": number, "sha256": sum_, "archive": f"{site()}/aegia-{number}.tar.gz", "news": news}
    except (ClientError, TimeoutError, ValueError, LookupError, TypeError):
        raise Trouble("update_unknown") from None


class Settings(page.Setup):
    installed = True

    def __init__(self, place, **local):
        super().__init__(place.home, Path.home() / ".hermes", telegram=place.telegram, openrouter=place.openrouter,
                         openai=place.openai, nous=place.nous, direct=place.direct, **local)
        self.place = place
        self.doing, self.well, self.offer, self.told, self.part, self.removed = None, None, None, None, None, False
        self._looked, self._reading = 0.0, None
        self.look_at_home()

    def look_at_home(self):
        config, env = homes.read_config(self.home), homes.read_env(self.home)
        ceiling = limits.settings(self.home / "limits.yaml")
        self.chat, self.telegram_on = CHAT in config["platforms"], "telegram" in config["platforms"]
        key = self.home / ".secrets/openrouter.key"
        self.api_key = key.read_text(encoding="utf-8").strip() if key.exists() else None
        self.keys = {name: env[service.variable] for name, service in direct_plans.KEYS.items() if env.get(service.variable)}
        self.now = {
            "access": homes._pilot(config).get("plan", "openrouter"), "model": config["model"]["default"],
            "per_day": f"{ceiling.per_day.normalize():f}" if ceiling.enabled and ceiling.per_day else "", "private": ceiling.zdr}
        self.now["free"] = self.now["per_day"] == f"{page.NOTHING:f}"

    async def look(self):
        """How she is, asked of herself and not too often."""
        if self.busy or time.monotonic() - self._looked < 4 or versions.current(self.home) is None:
            return
        self._looked = time.monotonic()
        self.well = await asyncio.to_thread(services.running, self.place)

    @property
    def busy(self):
        return self._work is not None and not self._work.done()

    def over(self):
        if self.busy:
            return False
        return time.monotonic() - self.seen > (5 if self.removed else IDLE)

    # --- What the owner may ask for

    async def task(self, name, wish):
        if name == "check":
            self.offer = None
            offer = await latest()
            newer = versions.order(offer["version"]) > versions.order(versions.current(self.home) or "0.0")
            self.offer = offer if newer else {"version": None}
            return
        if self.busy:
            raise Trouble("busy")
        if self.removed or running(self.home, os.getpid()) is None:
            raise Trouble("page_old")
        works = await getattr(self, "_works_" + name, self._unknown)(wish)
        self.doing, self.told, self.failed, self.part = name, None, None, None
        self.steps = {step: "wait" for step in works}
        self._work = asyncio.create_task(self._go(works, self._ended_well))

    async def _unknown(self, wish):
        raise Trouble("step_failed", what="task")

    async def _ended_well(self):
        self.told, self._looked = self.doing, 0.0
        if not self.removed:
            await asyncio.to_thread(self.look_at_home)

    async def _works_restart(self, wish):
        async def services_():
            await asyncio.to_thread(services.stop, self.place)
            await asyncio.to_thread(versions.start, self.home)
        return {"services": services_}

    async def _works_brain(self, wish):
        choice = homes.Choice(**await self._brain(wish))
        return self._changing(lambda: homes.change_model(choice, self.place))

    async def _works_telegram(self, wish):
        if self.owner is None:
            raise Trouble("bot_first")
        token, owner = self.token, self.owner

        def add():
            homes.add_channel("telegram", self.place, token=token, owner=owner)

        async def hello():
            say = words.speaker(homes.read_config(self.home)["display"]["language"])
            try:
                await self._bot("sendMessage", chat_id=owner, text=say("hello_here"))
            except Trouble:
                log.warning("The greeting was not delivered")
            self._forget_bot()
        return {**self._changing(add), "hello": hello}

    async def _works_chat(self, wish):
        return self._changing(lambda: homes.add_channel(CHAT, self.place))

    async def _works_drop(self, wish):
        name = wish.get("channel")
        if name not in ("telegram", CHAT) or not (self.chat and self.telegram_on):
            raise Trouble("where_first")
        return self._changing(lambda: homes.drop_channel(name, self.place))

    def _changing(self, change):
        """Her settings are changed while she rests. If she does not start with the new ones, the old ones come back."""
        files = ("config.yaml", ".env", "limits.yaml", "reviewer.yaml", ".secrets/openrouter.key", "auth.json")
        before = {}

        def put_back():
            for name, body in before.items():
                homes.private(self.home / name, body) if body is not None else (self.home / name).unlink(missing_ok=True)

        async def home():
            await asyncio.to_thread(services.stop, self.place)
            before.update({name: (self.home / name).read_text(encoding="utf-8") if (self.home / name).exists() else None for name in files})
            try:
                await asyncio.to_thread(change)
            except Exception:
                put_back()
                await asyncio.to_thread(versions.start, self.home)
                raise

        async def services_():
            try:
                await asyncio.to_thread(versions.start, self.home)
            except services.NotStarted:
                put_back()
                await asyncio.to_thread(versions.start, self.home)
                raise Trouble("change_undone") from None
        return {"home": home, "services": services_}

    async def _works_update(self, wish):
        offer = self.offer
        if not offer or not offer["version"]:
            raise Trouble("update_unknown")

        async def download():
            await asyncio.to_thread(versions.fetch, self.home, offer)

        async def build():
            await asyncio.to_thread(versions.build, self.home, offer["version"], self._heard)
        return {"download": download, "build": build, "switch": self._switching(offer["version"])}

    async def _works_back(self, wish):
        if (name := versions.previous(self.home)) is None:
            raise Trouble("update_unknown")
        return {"switch": self._switching(name)}

    async def works_of_installer(self):
        """The installer was started again: with a newer version, or after the program had been removed and the data kept."""
        own = versions.mine()
        if versions.current(self.home) is None:
            async def services_():
                await asyncio.to_thread(versions.bring_link, self.home, own)
                await asyncio.to_thread(versions.start, self.home)
            return "return", {"services": services_}
        return "update", {"switch": self._switching(own)}

    def begin(self, name, works):
        self.doing, self.steps = name, {step: "wait" for step in works}
        self._work = asyncio.create_task(self._go(works, self._ended_well))

    def _heard(self, kind, value):
        self.part = value if kind == "part" and value < 100 else None

    def _switching(self, name):
        async def switch():
            try:
                await asyncio.to_thread(versions.go, self.place, name)
            finally:
                self.offer = None
        return switch

    async def _works_remove(self, wish):
        data = wish.get("data") is True

        async def stop():
            await asyncio.to_thread(versions.remove, self.place, data)

        async def files():
            self.removed = True
            versions.sweep(self.home, data)
        return {"stop": stop, "files": files}

    async def _go(self, works, end):
        async def told(work):
            try:
                await work()
            except versions.Trouble as exc:  # they are made where the page is not known
                raise Trouble(exc.args[0]) from None
        await super()._go({step: lambda work=work: told(work) for step, work in works.items()}, end)

    async def chat_link(self):
        from ..chat import address

        try:
            return await asyncio.to_thread(address, self.place.chat_port, (self.home / ".secrets/chat.key").read_text().strip())
        except (OSError, ValueError, LookupError):
            raise Trouble("chat_unreachable") from None

    def view(self, say):
        if isinstance(self.failed, Trouble):  # the setup's own words speak of its last button
            known = {"step_failed": "change_failed", "not_started": "change_not_started", "not_started_file": "change_not_started"}
            if name := known.get(self.failed.key):
                self.failed = Trouble(name, **({"what": self.failed.values["what"]} if name == "change_failed" else {}))
        seen = super().view(say)
        now, back = (None, None) if self.removed else (versions.current(self.home), versions.previous(self.home))
        news = (self.offer or {}).get("news") or {}
        lang = next((name for name in (say("this_language"), words.ENGLISH) if name in news), None)
        seen["settings"] = {
            **self.now, "well": self.well, "busy": self.busy, "doing": self.doing, "told": self.told, "part": self.part, "removed": self.removed,
            "version": now, "back": back, "forgets": bool(back) and versions.forgets(self.home), "since": versions.state(self.home).get("at") if back else None,
            "offer": self.offer and {"version": self.offer["version"], "news": str(news[lang])[:2000] if lang else ""}, "folder": str(self.home)}
        return seen


# --- Opening it


def running(home, pid=None):
    """The address of a page that is already open, or of the one with this number: two of them must not change her at the same time."""
    import psutil

    try:
        said = json.loads((home / PAGE).read_text(encoding="utf-8"))
        return said["url"] if pid in (None, said["pid"]) and abs(psutil.Process(said["pid"]).create_time() - said["since"]) < 2 else None
    except (OSError, ValueError, LookupError, TypeError, psutil.Error):
        return None


def remember(home, url):
    import psutil

    homes.private(home / PAGE, json.dumps({"url": url, "pid": os.getpid(), "since": psutil.Process().create_time()}))


def real(home):
    """The version's own Python, not the link: the link may turn while the page is open."""
    name = versions.current(home)
    return bring.python(versions.root(home, name)) if name else Path(sys.executable)


def link(home, seconds=40):
    """Open the page from another program of hers and return its address. It outlives that program."""
    if url := running(home):
        return url
    command = [str(real(home)), "-X", "utf8", "-m", "aegia_plugin.install", "--link"]
    env, more = keeper.environment(home), {"creationflags": keeper.NO_WINDOW}
    if services.SYSTEMD:
        address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
        env.setdefault("XDG_RUNTIME_DIR", str(Path(address.removeprefix("unix:path=")).parent) if address.startswith("unix:path=/") else f"/run/user/{os.getuid()}")
        # What a service starts is ended together with it, unless it has a place of its own.
        command = ["systemd-run", "--user", "--scope", "--quiet", "--collect", *command]
    elif not bring.WINDOWS:
        more = {"start_new_session": True}
    process = subprocess.Popen(command, cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, encoding="utf-8", **more)
    import threading

    late = threading.Timer(seconds, process.kill)
    late.start()
    try:
        return next((line.strip() for line in process.stdout if line.startswith("http://127.0.0.1:")), None)
    finally:
        late.cancel()
        process.stdout.close()
