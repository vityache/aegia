"""Install Aegia from nothing, the way a new owner does, and talk to her. Nothing real is touched.

A private systemd user manager with its own empty HOME runs the services; Telegram and
OpenRouter are the stand's stand-ins; packages come from uv's cache, so no network is needed.
The one-command installer itself is run, the page is filled in over HTTP like a browser does.

"telegram" goes through OpenRouter; "chat" is the browser chat on a ChatGPT plan, where nothing is typed at all;
"nous" is the same chat on a Nous Portal account; "mistral" and "zai" are plans with a key.

With "keeper" at the end Aegia is kept running the way it is done on a Mac and on Windows, without systemd,
and the installer speaks to a window as on Windows.

Usage: rehearse_install.py <empty folder with a short path> telegram|chat|nous|mistral|zai [port] [keeper]
"""

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from aiohttp import ClientSession, CookieJar

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "1234567:AAEstandonlystandonlystandonlystand0"
ANSWER = "Проверка стенда завершена"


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
        if way in ("mistral", "zai"):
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


async def talk(link, post, fake):
    """The browser's part in the chat itself, by its real name."""
    from yarl import URL

    link = URL(link)
    here, named = f"http://127.0.0.1:{link.port}", {"Host": f"{link.host}:{link.port}"}
    async with ClientSession() as browser:
        async with browser.get(here + link.path_qs, headers=named, allow_redirects=False) as answer:
            named["Cookie"] = "; ".join(f"{name}={cookie.value}" for name, cookie in answer.cookies.items())

        async def heard():
            async with browser.get(here + "/start", headers=named) as answer:
                return [row for row in (await answer.json())["messages"] if not row["mine"]]

        async def said(text, times=1):
            return sum(text in row["text"] for row in await heard()) >= times

        async def send(path, **body):
            async with browser.post(here + path, headers={**named, "Origin": f"http://{named['Host']}"}, **body) as answer:
                assert answer.status == 200, await answer.text()

        async def card():
            return next((row for row in await heard() if row.get("card")), None)

        assert await said("Soy Aegia"), "no greeting"
        await send("/message", data={"text": "Buenos días"})
        await until(lambda: said(ANSWER), 60, "no answer in the chat")
        # The stand's model is no reviewer, so the step comes to the owner as a card.
        await post("/ctl/model-choices", [{"name": "terminal", "args": {"command": "mkdir ~/rehearsal"}}], fake)
        await send("/message", data={"text": "Crea una carpeta"})
        asked = await until(card, 60, "no card in the chat")
        await send("/press", json={"id": asked["id"], "picked": [asked["card"]["buttons"][0][0]]})
        await until(lambda: said(ANSWER, 2), 60, "no answer after the card")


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
    if way not in ("telegram", "chat", "nous", "mistral", "zai") or port in (8765, 8766, 8787, 8788) or folder.exists() and any(folder.iterdir()):
        raise SystemExit(__doc__)
    real, home, run = Path.home(), folder / "home", folder / "run"
    for path in (home, run, folder / "telegram", folder / "tools"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Staying on after logout is a setting of the real account.
    (folder / "tools/loginctl").write_text("#!/bin/sh\nexit 0\n")
    (folder / "tools/loginctl").chmod(0o755)
    make_hermes(home / ".hermes")
    before = {path: path.read_bytes() for path in (home / ".hermes").rglob("*") if path.is_file()}
    subprocess.run(["bash", ROOT / "scripts/pack.sh", folder / "aegia.tar.gz"], check=True, stdout=subprocess.DEVNULL)
    commit = re.search(r'^commit = "(\w+)"', (ROOT / "requirements/hermes.toml").read_text(), re.M)[1]
    subprocess.run(["git", "-C", real / ".aegia/hermes-source", "archive", "--format=tar.gz", "--prefix=hermes-agent/",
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
        install = child("install.log", ["sh", ROOT / "scripts/install.sh"], {
            "UV_CACHE_DIR": f"{real}/.cache/uv", "UV_OFFLINE": "1", "UV_PYTHON_INSTALL_DIR": f"{real}/.local/share/uv/python",
            "AEGIA_ARCHIVE": f"{folder}/aegia.tar.gz", "AEGIA_HERMES_ARCHIVE": f"{folder}/hermes.tar.gz",
            **({"AEGIA_SETUP_KEEPER": "1", "AEGIA_SETUP_WINDOW": "1"} if kept else {}), "AEGIA_SETUP_TELEGRAM": fake, "AEGIA_SETUP_OPENROUTER": fake + "/llm/v1", "AEGIA_SETUP_SIGN_IN": fake + "/stand-auth",
            "AEGIA_SETUP_OPENAI": fake, "AEGIA_SETUP_NOUS": fake, "AEGIA_SETUP_DIRECT": fake + "/direct/v1"})
        asyncio.run(drive(home, fake, log.read_text, way))
        assert install.wait(timeout=60) == 0, log.read_text()
        if kept:
            marks = [line for line in log.read_text().splitlines() if line.startswith("@")]
            assert marks == ["@step 2", "@step 3", "@done 1"], marks
            survives_a_fall(home / ".aegia")
        again = subprocess.run(["sh", ROOT / "scripts/install.sh"], env=env, capture_output=True, text=True, timeout=20)
        assert again.returncode == 3, again.stdout + again.stderr
        assert {path: path.read_bytes() for path in before} == before, "the old Hermes changed"
        errors = (home / ".aegia/logs/errors.log").read_text()
        assert " ERROR " not in errors and "continuing without it" not in errors, errors
        print(f"Installed, greeted, answered. {time.monotonic() - started:.0f} s. Logs: {folder}")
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
