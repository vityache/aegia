"""Install Aegia from nothing, the way a new owner does, and talk to her. Nothing real is touched.

A private systemd user manager with its own empty HOME runs the services; Telegram and
OpenRouter are the stand's stand-ins; packages come from uv's cache, so no network is needed.
The one-command installer itself is run, the page is filled in over HTTP like a browser does.

"telegram" goes through OpenRouter; "chat" is the browser chat on a ChatGPT plan, where nothing is typed at all;
"nous" is the same chat on a Nous Portal account; "mistral", "opencode", "qwen" and "deepseek" are
services with a key.

With "keeper" at the end Aegia is kept running the way it is done on a Mac and on Windows, without systemd,
and the installer speaks to a window as on Windows.

"chat" goes on after the installation: an update from a site on this computer, the way back, another service,
removal, another installation over the data that stayed, and removal for good. With AEGIA_REHEARSE_FROM=<archive of an
older version> that one is installed first, and the update is the real one, to what lies in this
folder; with AEGIA_REHEARSE_SITE=https://aegia.dev it is fetched from there.

Usage: rehearse_install.py <empty folder with a short path> telegram|chat|nous|mistral|opencode|qwen|deepseek [port] [keeper]
"""

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from aiohttp import ClientSession, CookieJar

sys.path.insert(0, str(Path(__file__).parent))
ROOT = Path(__file__).resolve().parents[1]
TOKEN = "1234567:AAEstandonlystandonlystandonlystand0"
ANSWER = "Проверка стенда завершена"
KEYS = ("mistral", "opencode", "qwen", "deepseek")


def make_hermes(root):
    (root / "memories").mkdir(parents=True)
    (root / "cron").mkdir()
    (root / "memories/USER.md").write_text("Se llama Ana.\n")
    (root / "cron/jobs.json").write_text(json.dumps({"jobs": [
        {"id": "a", "name": "Regar", "prompt": "Recuérdame regar", "schedule": {"kind": "cron", "expr": "0 9 * * 1"}}]}))


async def until(check, seconds, what):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := await check():
            return value
        await asyncio.sleep(0.5)
    raise SystemExit(f"FAILED: {what}")


async def drive(home, fake, shown, way):
    async def link():
        found = re.search(r"http://127\.0\.0\.1:\d+/\?k=[\w-]+", shown())
        return found and found[0]

    link = await until(link, 900, "the page did not open")
    origin = link.split("/?")[0]
    async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as browser:
        async def post(path, body, base=origin):
            async with browser.post(base + path, json=body, headers={"Origin": origin}) as answer:
                text = await answer.text()
                assert answer.status == 200, (path, text)
                return json.loads(text)

        async def state():
            async with browser.get(origin + "/state") as answer:
                return await answer.json()

        async def said(text):
            async with browser.get(fake + "/ctl/events?since=0") as answer:
                return any(event["dir"] == "out" and text in (event.get("text") or "") for event in await answer.json())

        async def installed(wish):
            await post("/finish", {"language": "es", "timezone": "Europe/Madrid", "source": "", "move": ["memory", "jobs"], **wish})
            seen = await until(lambda: finished(state), 150, "the setup did not finish")
            assert seen["done"], seen["failed"]

        await (await browser.get(link)).read()
        if way == "nous":
            async def confirmed():
                return (await state())["devices"]["nous"]["signed"]

            await (await browser.get(origin + "/device/nous")).read()
            await until(confirmed, 20, "the Portal sign-in did not finish")
            model = (await post("/models", {"access": "nous"}))["models"][0]["id"]
            await installed({"chat": True, "access": "nous", "model": model, "per_day": "4"})
        if way in KEYS:
            await post("/key/" + way, {"key": "stand-only-plan-key-nothing-real"})
            async with browser.get(f"{origin}/{way}/models") as answer:
                model = (await answer.json())["models"][0]["id"]
            await installed({"chat": True, "access": way, "model": model})
        if way == "chat":
            await (await browser.get(origin + "/chatgpt")).read()
            async with browser.get(origin + "/chatgpt/models") as answer:
                model = (await answer.json())["models"][0]["id"]
            await installed({"chat": True, "access": "chatgpt", "model": model})
        if way != "telegram":
            async with browser.get(origin + "/chat", allow_redirects=False) as answer:
                assert answer.status == 303, await answer.text()
                await talk(answer.headers["Location"], post, fake)
            async with browser.get(fake + "/ctl/events?since=0") as answer:
                assert any(event["dir"] == "model" and "ВЛАДЕЛЕЦ: Crea una carpeta" in event["text"] for event in await answer.json()), \
                    "the second reviewer saw no conversation"
            assert (home / "rehearsal").is_dir(), "the allowed command did not run"
            return
        await post("/bot", {"token": TOKEN})
        await post("/ctl/message", {"text": "/start " + (await state())["link"].split("start=")[1]}, fake)
        await until(lambda: owner(state), 10, "the owner was not recognized")
        await (await browser.get(origin + "/openrouter")).read()
        model = (await post("/models", {}))["picks"][0]["id"]
        await installed({"telegram": True, "model": model, "per_day": "4"})
        assert await said("Soy Aegia"), "no greeting"
        await post("/ctl/message", {"text": "Buenos días"}, fake)
        await until(lambda: said(ANSWER), 60, "no answer in the chat")


class Talk:
    """The browser's part in the chat itself, by its real name."""

    def __init__(self, link):
        from yarl import URL

        self.link = URL(link)
        self.here, self.named = f"http://127.0.0.1:{self.link.port}", {"Host": f"{self.link.host}:{self.link.port}"}

    async def __aenter__(self):
        self.browser = ClientSession()
        async with self.browser.get(self.here + self.link.path_qs, headers=self.named, allow_redirects=False) as answer:
            self.named["Cookie"] = "; ".join(f"{name}={cookie.value}" for name, cookie in answer.cookies.items())
        return self

    async def __aexit__(self, *_):
        await self.browser.close()

    async def heard(self):
        async with self.browser.get(self.here + "/start", headers=self.named) as answer:
            return [row for row in (await answer.json())["messages"] if not row["mine"]]

    async def answers(self):
        # The stand's model also words the step on a card, so its answer is what begins with these words.
        return sum(row["text"].lstrip().startswith(ANSWER) for row in await self.heard())

    async def send(self, path, **body):
        async with self.browser.post(self.here + path, headers={**self.named, "Origin": f"http://{self.named['Host']}"}, **body) as answer:
            assert answer.status == 200, await answer.text()
            return await answer.json()

    async def say(self, text):
        """Something is said and answered."""
        before = await self.answers()

        async def more():
            return await self.answers() > before
        await self.send("/message", data={"text": text})
        await until(more, 60, "no answer in the chat")


async def talk(link, post, fake):
    async with Talk(link) as chat:
        async def card():
            return next((row for row in await chat.heard() if row.get("card")), None)

        async def twice():
            return await chat.answers() >= 2

        assert any("Soy Aegia" in row["text"] for row in await chat.heard()), "no greeting"
        await chat.say("Buenos días")
        # The stand's model is no reviewer, so the step comes to the owner as a card.
        await post("/ctl/model-choices", [{"name": "terminal", "args": {"command": "mkdir ~/rehearsal"}}], fake)
        await chat.send("/message", data={"text": "Crea una carpeta"})
        asked = await until(card, 60, "no card in the chat")
        await chat.send("/press", json={"id": asked["id"], "picked": [asked["card"]["buttons"][0][0]]})
        await until(twice, 60, "no answer after the card")


# --- What comes after the installation


def site(folder, archive):
    """The same Aegia under a higher number, as the site would offer her."""
    import tarfile

    import latest

    with tarfile.open(archive) as packed:
        packed.extractall(folder / "newer", filter="data")
    for name in ("pyproject.toml", "plugin.yaml"):
        path = folder / "newer/aegia" / name
        path.write_bytes(re.sub(rb"(?m)^(version(?: = |: )\"?)[\d.]+", rb"\g<1>9.0.0", path.read_bytes(), count=1))
    with tarfile.open(folder / "newer.tar.gz", "w:gz") as packed:
        packed.add(folder / "newer/aegia", "aegia")
    latest.publish(folder / "newer.tar.gz", folder / "site", "9.0.0", {"es": "Más rápida."})


async def afterwards(home, public_folder, port, env, install, tell=print):
    """Update, go back, change the service, remove, install again, remove for good. Every step ends with a word from her.

    ``install`` starts the installer once more and gives the address its page has.
    """
    from aiohttp import web

    began = time.monotonic()
    python = Path(os.path.realpath(home / "venv"), "Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    public = web.Application()
    public.router.add_static("/", public_folder)
    runner = web.AppRunner(public)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    env = {**env, "AEGIA_SITE": os.environ.get("AEGIA_REHEARSE_SITE") or f"http://127.0.0.1:{port}"}
    done = lambda text: tell(f"  {text}: {time.monotonic() - began:.0f} s", flush=True)

    @asynccontextmanager
    async def page(link):
        origin = link.split("/?")[0]
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as browser:
            async def call(path, body=None):
                how = browser.get(origin + path) if body is None else browser.post(origin + path, json=body, headers={"Origin": origin})
                async with how as answer:
                    text = await answer.text()
                    assert answer.status == 200, (path, text)
                    return json.loads(text)

            async def rest():
                now = await call("/state")
                return None if now["settings"]["busy"] else now

            async def do(name, body=None, version=None):
                await call("/task/" + name, body or {})
                now = await until(rest, 400, name + " did not end")
                assert not now["failed"] and now["settings"]["told"] == name, now
                assert now["settings"]["version"] == (version or first), now
                return now

            async def word(text):
                async with browser.get(origin + "/chat", allow_redirects=False) as answer:
                    assert answer.status == 303, await answer.text()
                    async with Talk(answer.headers["Location"]) as chat:
                        await chat.say(text)
                        assert any("Soy Aegia" in row["text"] for row in await chat.heard()), "the conversation is gone"
            await (await browser.get(link)).read()
            yield call, rest, do, word

    async def settings():
        process = await asyncio.create_subprocess_exec(str(python), "-X", "utf8", "-m", "aegia_plugin.install", "--link", env=env,
                                                       cwd=home.parent, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        return (await asyncio.wait_for(process.stdout.readline(), 60)).decode().strip()

    try:
        link = await settings()
        assert link == await settings(), "a second page was opened"
        async with page(link) as (call, rest, do, word):
            now = await call("/state")
            first, newer = now["settings"]["version"], json.loads((public_folder / "latest.json").read_text(encoding="utf-8"))["version"]
            await do("restart")
            now = await call("/state")
            assert now["settings"]["well"] and now["settings"]["access"] == "chatgpt", now
            await call("/task/check", {})
            await do("update", version=newer)
            assert "transport: aegia" in (home / "config.yaml").read_text(encoding="utf-8"), "one action would be asked about twice"
            await word("¿Sigues ahí?")
            done("updated and answered")
            await do("back")
            await word("¿Y ahora?")
            done("went back and answered")
            await call("/key/mistral", {"key": "stand-only-plan-key-nothing-real"})
            model = (await call("/mistral/models"))["models"][0]["id"]
            await do("brain", {"access": "mistral", "model": model})
            await word("¿Con qué piensas?")
            done("changed the service and answered")
            await call("/task/remove", {"data": False})
            now = await until(rest, 120, "the removal did not end")
            assert now["settings"]["removed"], now
        await until(lambda: gone(home / "versions", python), 120, "the program was not removed")
        assert (home / "config.yaml").exists() and (home / "state.db").exists() and not (home / "keeper.state").exists()
        done("removed, the data stayed")
        async with page(await install()) as (call, rest, do, word):
            now = await until(rest, 200, "she did not come back")
            assert not now["failed"] and now["settings"]["told"] == "return" and now["settings"]["access"] == "mistral", now
            await word("¿Te acuerdas de mí?")
            done("installed again and answered")
            no_errors(home)
            await call("/task/remove", {"data": True})
            await until(rest, 120, "the removal did not end")
        await until(lambda: gone(home), 120, "her folder was not removed")
        done("removed for good")
    finally:
        await runner.cleanup()


def no_errors(home):
    errors = (home / "logs/errors.log").read_text(encoding="utf-8")
    assert " ERROR " not in errors and "continuing without it" not in errors, errors
    # Since 0.1.4 the program that reads windows comes with her, on every system.
    if json.loads(((home / "venv").resolve().parent / "built.json").read_text(encoding="utf-8")).get("driver"):
        said = in_home(home, "import os, subprocess; from aegia_plugin.core import desktop; desktop.find_driver(); "
                             "print(subprocess.run([os.environ[desktop.DRIVER], '--version'], capture_output=True, text=True, timeout=30).stdout)")
        assert "cua-driver" in said, said


async def gone(*paths):
    return not any(os.path.lexists(path) for path in paths)


async def owner(state):
    return (await state())["owner"]


async def finished(state):
    seen = await state()
    return seen if seen["done"] or seen["failed"] else None


def in_home(home, line):
    code = f"from pathlib import Path; from aegia_plugin.install import keeper; home = Path({str(home)!r}); {line}"
    python = home / ("venv/Scripts/python.exe" if sys.platform == "win32" else "venv/bin/python")
    return subprocess.run([python, "-X", "utf8", "-c", code], env={**os.environ, "HOME": str(home.parent), "HERMES_HOME": str(home)},
                          capture_output=True, text=True, check=True, timeout=90).stdout


def survives_a_fall(home):
    """Both programs are killed the hard way and must come back; the end must be a clean one."""
    pids = lambda: json.loads((home / "keeper.state").read_text())
    before = pids()
    for name in ("door", "gateway"):
        os.kill(before[name], 9)
    deadline = time.monotonic() + 60
    while (now := pids()) and not (now["door"] and now["gateway"] and now["door"] != before["door"] and now["gateway"] != before["gateway"]):
        assert time.monotonic() < deadline, now
        time.sleep(0.5)
    while in_home(home, "print(keeper.gateway_state(home, keeper.state(home)['gateway']).get('gateway_state'))").strip() != "running":
        assert time.monotonic() < deadline, "the gateway did not come back"
        time.sleep(1)
    port = json.loads((home / "keeper.json").read_text())["port"]
    while in_home(home, f"print(keeper.answers('http://127.0.0.1:{port}/health/paid'))").strip() != "True":
        assert time.monotonic() < deadline, "the door did not come back"
        time.sleep(1)
    in_home(home, "keeper.stop(home)")
    assert not (home / "keeper.state").exists(), "the keeper did not stop"
    log, killed = (home / "logs/keeper.log").read_text(encoding="utf-8"), " ended with 9" if sys.platform == "win32" else " ended with -9"
    assert "stopped" in log and "did not stop by itself" not in log, log
    assert log.count(" ended with ") == log.count(killed) == 2, log


def main():
    kept = sys.argv[-1] == "keeper"
    given = sys.argv[1:-1] if kept else sys.argv[1:]
    if len(given) < 2:
        raise SystemExit(__doc__)
    folder, way, port = Path(given[0]).resolve(), given[1], int(given[2]) if len(given) > 2 else 8799
    if way not in ("telegram", "chat", "nous", *KEYS) or port in (8765, 8766, 8787, 8788) or folder.exists() and any(folder.iterdir()):
        raise SystemExit(__doc__)
    real, home, run = Path.home(), folder / "home", folder / "run"
    for path in (home, run, folder / "telegram", folder / "tools"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Staying on after logout is a setting of the real account.
    (folder / "tools/loginctl").write_text("#!/bin/sh\nexit 0\n")
    (folder / "tools/loginctl").chmod(0o755)
    make_hermes(home / ".hermes")
    before = {path: path.read_bytes() for path in (home / ".hermes").rglob("*") if path.is_file()}
    older = os.environ.get("AEGIA_REHEARSE_FROM")
    if older:
        (folder / "aegia.tar.gz").write_bytes(Path(older).read_bytes())
    subprocess.run(["bash", ROOT / "scripts/pack.sh", folder / ("newer.tar.gz" if older else "aegia.tar.gz")], check=True, stdout=subprocess.DEVNULL)
    commit = re.search(r'^commit = "(\w+)"', (ROOT / "requirements/hermes.toml").read_text(), re.M)[1]
    subprocess.run(["git", "-C", os.environ.get("AEGIA_REHEARSE_HERMES") or real / ".aegia/hermes-source", "archive", "--format=tar.gz", "--prefix=hermes-agent/",
                    commit, "-o", folder / "hermes.tar.gz"], check=True)
    fake, log = f"http://127.0.0.1:{port}", folder / "install.log"
    env = {"PATH": f"{folder}/tools:{real}/.local/bin:/usr/bin:/bin", "HOME": str(home), "XDG_RUNTIME_DIR": str(run), "LANG": "es_ES.UTF-8"}
    children = []

    def child(name, command, more, **options):
        with (folder / name).open("w") as out:
            children.append(subprocess.Popen([str(part) for part in command], env={**env, **more}, stdout=out, stderr=out, **options))
        return children[-1]

    try:
        # The scope belongs to the real manager only as a group of processes; units and settings are the private one's.
        child("systemd.log", ["systemd-run", "--user", "--scope", "-q", "-p", "Delegate=yes", "env", "-u", "DBUS_SESSION_BUS_ADDRESS",
                              f"HOME={home}", f"XDG_RUNTIME_DIR={run}", "/usr/lib/systemd/systemd", "--user"],
              {"XDG_RUNTIME_DIR": os.environ["XDG_RUNTIME_DIR"], "HOME": str(real)})
        child("fake.log", [sys.executable, "fake_bot_api.py", "--port", port, "--run-dir", folder / "telegram", "--user-id", 777001],
              {"AEGIA_STAND_INSTALL": "1", "AEGIA_STAND_PRICED": "1", "PYTHONDONTWRITEBYTECODE": "1", "HERMES_HOME": str(folder / "telegram")},
              cwd=ROOT / "scripts/stand")
        while subprocess.run(["systemctl", "--user", "show-environment"], env=env, capture_output=True).returncode:
            time.sleep(0.2)
        started = time.monotonic()
        more = {
            "UV_CACHE_DIR": f"{real}/.cache/uv", "UV_OFFLINE": "1", "UV_PYTHON_INSTALL_DIR": f"{real}/.local/share/uv/python",
            "AEGIA_ARCHIVE": f"{folder}/aegia.tar.gz", "AEGIA_HERMES_ARCHIVE": f"{folder}/hermes.tar.gz",
            **({"AEGIA_SETUP_KEEPER": "1", "AEGIA_SETUP_WINDOW": "1"} if kept else {}), "AEGIA_SETUP_TELEGRAM": fake, "AEGIA_SETUP_OPENROUTER": fake + "/llm/v1", "AEGIA_SETUP_SIGN_IN": fake + "/stand-auth",
            "AEGIA_SETUP_OPENAI": fake, "AEGIA_SETUP_NOUS": fake, "AEGIA_SETUP_DIRECT": fake + "/direct/v1"}
        install = child("install.log", ["sh", ROOT / "scripts/install.sh"], more)
        given = {**env, **more}
        asyncio.run(drive(home, fake, log.read_text, way))
        assert install.wait(timeout=60) == 0, log.read_text()
        if kept:
            marks = [line for line in log.read_text().splitlines() if line.startswith("@") and not line.startswith("@part ")]
            assert marks == ["@step 2", "@step 3", "@done 1"], marks
            survives_a_fall(home / ".aegia")
        elif way != "telegram":  # without a chat it is the settings page, and that one stays open
            again = subprocess.run(["sh", ROOT / "scripts/install.sh"], env=given, capture_output=True, text=True, timeout=60)
            assert again.returncode == 0 and "http://aegia.localhost:" in again.stdout, again.stdout + again.stderr
        no_errors(home / ".aegia")
        print(f"Installed, greeted, answered. {time.monotonic() - started:.0f} s. Logs: {folder}", flush=True)
        if way == "chat":
            async def anew():
                process = child("again.log", ["sh", ROOT / "scripts/install.sh"], more)

                async def link():
                    assert process.poll() is None, (folder / "again.log").read_text()
                    found = re.search(r"http://127\.0\.0\.1:\d+/\?k=[\w-]+", (folder / "again.log").read_text())
                    return found and found[0]
                return await until(link, 300, "the installer did not open her page again")

            if older:
                import latest

                latest.main(folder / "newer.tar.gz", folder / "site")
            else:
                site(folder, folder / "aegia.tar.gz")
            asyncio.run(afterwards(home / ".aegia", folder / "site", port + 1, given, anew))
        assert {path: path.read_bytes() for path in before} == before, "the old Hermes changed"
    finally:
        if kept and (home / ".aegia/venv").exists():
            in_home(home / ".aegia", "keeper.stop(home)")
        subprocess.run(["systemctl", "--user", "exit"], env=env, capture_output=True, timeout=60)
        for process in reversed(children):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()


if __name__ == "__main__":
    main()
