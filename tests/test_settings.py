"""An Aegia that is already here: changing what was set up, updating, going back and removing."""

import asyncio
from contextlib import asynccontextmanager
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from aiohttp import ClientSession, CookieJar, web
from aiohttp.test_utils import TestServer
import pytest
import yaml

import test_install as first
from test_install import MODEL, OWNER, TOKEN, choice, until

from aegia_plugin.core import desktop, limits, strong
from aegia_plugin.core.channels import CHAT
from aegia_plugin.install import bring, home as homes, page, services, settings, versions, words

ROOT = Path(__file__).resolve().parents[1]
KEY = first.fake_openrouter.KEY


def version(home, name, hermes="hermes-a"):
    folder = home / "versions" / name
    (folder / "venv").mkdir(parents=True)
    (home / "versions" / hermes).mkdir(exist_ok=True)
    (folder / bring.BUILT).write_text(json.dumps({"hermes": hermes}))
    return folder


class Seen:
    """The services of a computer: they only write down what they are told. A version in ``broken`` does not start."""

    def __init__(self, place):
        self.place, self.home, self.calls, self.broken, self.running = place, place.home, [], set(), True

    def start(self, home):
        now = versions.current(home)
        self.calls.append("start " + now)
        if now in self.broken or (home / "bad").exists():
            raise services.NotStarted("", "x")


@pytest.fixture
def aegia(tmp_path, monkeypatch):
    home = tmp_path / "new" / ".aegia"
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "new")
    monkeypatch.setenv("HERMES_HOME", str(home))
    for name, value in {"HOME": home, "VERSIONS": home / "versions", "LINK": home / "venv", "LOG": home / "setup.log"}.items():
        monkeypatch.setattr(bring, name, value)
    place = homes.Place(home, 8790, 8791)
    homes.write(choice(chat=True, token=None, owner=1), place)
    homes.finished(home)
    bring.turn(version(home, "0.1.0"))
    seen = Seen(place)
    monkeypatch.setattr(services, "stop", lambda _: seen.calls.append("stop"))
    monkeypatch.setattr(services, "remove", lambda _: seen.calls.append("remove"))
    monkeypatch.setattr(services, "running", lambda _: seen.running)
    monkeypatch.setattr(versions, "start", seen.start)
    return seen


# --- What was set up


@pytest.mark.parametrize("before, after", [*(("openrouter", name) for name in homes.ACCESS), ("chatgpt", "zai"),
                                           *((name, "openrouter") for name in ("chatgpt", "mistral", "grok"))])
def test_another_service_leaves_nothing_of_the_old_one_and_everything_of_the_owner(tmp_path, monkeypatch, before, after):
    home = tmp_path / ".aegia"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(home))
    place = homes.Place(home, 8790, 8791)
    homes.write(choice(access=before, key="old-secret-of-the-owner"), place)
    config = homes.read_config(home)
    config["mcp_servers"] = {"calendar": {"url": "https://x.example"}}
    config["platform_toolsets"]["telegram"].append("calendar")
    homes.private(home / "config.yaml", homes._yaml(config))
    homes.private(home / ".env", (home / ".env").read_text() + "# mine\nOWN_KEY=a=b\n")
    wish = choice(access=after, key=KEY, model="other/model", per_day=Decimal("7"))
    homes.change_model(wish, place)
    now, new, env = homes.read_config(home), homes.config(wish, place), homes.read_env(home)
    assert now["model"] == new["model"] and now["providers"] == new["providers"]
    assert {name: now["auxiliary"].get(name) for name in new["auxiliary"]} == new["auxiliary"]
    assert homes._pilot(now) == homes._pilot(new)
    assert set(now["platform_toolsets"]["telegram"]) == {*new["platform_toolsets"]["telegram"], "calendar"} and now["mcp_servers"]
    assert env["OWN_KEY"] == "a=b" and "# mine" in (home / ".env").read_text() and env["TELEGRAM_BOT_TOKEN"] == TOKEN
    fresh = tmp_path / "fresh/.aegia"
    monkeypatch.setenv("HERMES_HOME", str(fresh))
    homes.write(wish, homes.Place(fresh, 8790, 8791))
    assert set(env) - {"OWN_KEY"} == set(homes.read_env(fresh)) and "old-secret-of-the-owner" not in (home / ".env").read_text()
    ceiling, meant = (limits.settings(folder / "limits.yaml") for folder in (home, fresh))
    assert ceiling.enabled == meant.enabled and (not meant.enabled or ceiling == meant)
    assert yaml.safe_load((home / "reviewer.yaml").read_text())["reviewer"]["provider"] == new["model"]["provider"]


def test_the_owners_own_limits_stay_and_a_chosen_model_is_allowed(aegia):
    homes.private(aegia.home / "limits.yaml", 'limits: {"enabled": true, "per_day": "4", "per_month": "50", "on_limit": "stop", "models": ["a/b"], "timezone": "Europe/Madrid"}\n')
    homes.change_model(choice(per_day=Decimal("6")), aegia.place)
    now = limits.settings(aegia.home / "limits.yaml")
    assert (now.per_day, now.per_month, now.timezone, now.models) == (Decimal("6"), Decimal("50"), "Europe/Madrid", ("a/b", MODEL))


def test_a_model_picked_in_a_conversation_goes_with_its_service(aegia):
    from gateway.config import Platform, load_gateway_config
    from gateway.session import SessionSource, SessionStore

    def store():
        known = load_gateway_config()
        return SessionStore(known.sessions_dir, known)

    talk = store()
    key = talk.get_or_create_session(SessionSource(platform=Platform.TELEGRAM, chat_id="1", chat_type="dm", user_id="1")).session_key
    talk.set_model_override(key, {"model": "x/y", "provider": "openrouter"})
    assert store().get_model_override(key)
    homes.change_model(choice(access="mistral"), aegia.place)
    assert store().get_model_override(key) is None


def test_the_second_place_to_talk_keeps_the_first_conversation(aegia):
    homes.add_channel("telegram", aegia.place, token=TOKEN, owner=OWNER)
    now, env = homes.read_config(aegia.home), homes.read_env(aegia.home)
    assert now["platforms"][CHAT]["extra"]["owner"] == "1" and homes._pilot(now)["owners"] == [1, OWNER]
    assert now["platform_toolsets"]["telegram"] == now["platform_toolsets"][CHAT] and now["platforms"]["telegram"]["enabled"]
    assert env["TELEGRAM_ALLOWED_USERS"] == str(OWNER) and env["AEGIA_CHAT_ALLOWED_USERS"] == "1"
    homes.drop_channel(CHAT, aegia.place)
    now, env = homes.read_config(aegia.home), homes.read_env(aegia.home)
    assert list(now["platforms"]) == list(now["platform_toolsets"]) == ["telegram"] and not [name for name in env if "CHAT_" in name]
    with pytest.raises(ValueError):
        homes.drop_channel("telegram", aegia.place)
    homes.add_channel(CHAT, aegia.place)
    assert homes.read_config(aegia.home)["platforms"][CHAT]["extra"] == {"port": 8791, "owner": "1"}


# --- Versions


def test_an_update_keeps_the_data_and_the_way_back(aegia):
    (aegia.home / "memories").mkdir(exist_ok=True)
    (aegia.home / "memories/USER.md").write_text("Ana")
    version(aegia.home, "0.2.0")
    versions.go(aegia.place, "0.2.0")
    assert aegia.calls == ["stop", "start 0.2.0"] and versions.current(aegia.home) == "0.2.0" and versions.previous(aegia.home) == "0.1.0"
    kept = aegia.home / "versions" / versions.state(aegia.home)["saved"]
    assert (kept / "memories/USER.md").read_text() == "Ana" and (kept / ".env").stat().st_mode & 0o77 == 0 and not (kept / "versions").exists()
    (aegia.home / "memories/USER.md").write_text("Ana, lawyer")
    assert not versions.forgets(aegia.home)  # the same Hermes reads its own data
    versions.go(aegia.place, "0.1.0")
    assert versions.current(aegia.home) == "0.1.0" and versions.previous(aegia.home) == "0.2.0"
    assert (aegia.home / "memories/USER.md").read_text() == "Ana, lawyer"


def test_a_version_that_does_not_start_changes_nothing(aegia, monkeypatch):
    (aegia.home / "state.db").write_text("old")
    version(aegia.home, "0.2.0")
    aegia.broken.add("0.2.0")

    def spoils(home):
        if versions.current(home) == "0.2.0":
            (home / "state.db").write_text("rewritten")
            (home / "new-thing").mkdir()
        aegia.start(home)

    monkeypatch.setattr(versions, "start", spoils)
    with pytest.raises(versions.Trouble, match="update_undone"):
        versions.go(aegia.place, "0.2.0")
    assert versions.current(aegia.home) == "0.1.0" and aegia.calls[-1] == "start 0.1.0" and versions.previous(aegia.home) is None
    assert (aegia.home / "state.db").read_text() == "old" and not (aegia.home / "new-thing").exists()


def test_the_way_back_over_another_hermes_takes_the_data_of_its_day(aegia):
    (aegia.home / "state.db").write_text("old")
    version(aegia.home, "0.2.0", "hermes-b")
    versions.go(aegia.place, "0.2.0")
    (aegia.home / "state.db").write_text("new")
    assert versions.forgets(aegia.home)
    versions.go(aegia.place, "0.1.0")
    assert (aegia.home / "state.db").read_text() == "old" and not versions.forgets(aegia.home)
    aside, = (aegia.home / "versions").glob("aside-*")
    assert (aside / "state.db").read_text() == "new"
    versions.go(aegia.place, "0.2.0")
    assert (aegia.home / "state.db").read_text() == "old"  # forward again nothing is replaced


@pytest.mark.parametrize("well", [True, False])
def test_a_computer_switched_off_in_the_middle(aegia, monkeypatch, well):
    version(aegia.home, "0.2.0")

    class Off(BaseException):
        pass

    def off(home):
        raise Off

    monkeypatch.setattr(versions, "start", off)
    with pytest.raises(Off):
        versions.go(aegia.place, "0.2.0")
    monkeypatch.setattr(versions, "start", aegia.start)
    aegia.running = well
    assert versions.settle(aegia.place) and not versions.settle(aegia.place)
    assert (versions.current(aegia.home), versions.previous(aegia.home)) == (("0.2.0", "0.1.0") if well else ("0.1.0", None))


def test_only_the_last_two_versions_are_kept(aegia):
    for name, hermes in (("0.2.0", "hermes-b"), ("0.3.0", "hermes-c")):
        version(aegia.home, name, hermes)
        versions.go(aegia.place, name)
    left = {path.name for path in (aegia.home / "versions").iterdir() if path.is_dir()}
    assert {name for name in left if not name.startswith("saved-")} == {"0.2.0", "0.3.0", "hermes-b", "hermes-c"}
    assert [name for name in left if name.startswith("saved-")] == [versions.state(aegia.home)["saved"]]


def test_no_room_for_a_copy_means_no_update(aegia, monkeypatch):
    version(aegia.home, "0.2.0")
    monkeypatch.setattr(versions.shutil, "disk_usage", lambda _: type("Room", (), {"free": 1000}))
    with pytest.raises(versions.Trouble, match="update_space"):
        versions.go(aegia.place, "0.2.0")
    assert versions.current(aegia.home) == "0.1.0" and aegia.calls[-1] == "start 0.1.0"


# --- Removing


@pytest.mark.parametrize("data", [False, True])
def test_removing_takes_the_program_and_only_what_was_asked_for(aegia, data):
    beside = aegia.home.parent / "letter.txt"
    beside.write_text("mine")
    (aegia.home / "memories").mkdir(exist_ok=True)
    (aegia.home / "memories/USER.md").write_text("Ana")
    version(aegia.home, "0.2.0")
    versions.go(aegia.place, "0.2.0")
    assert all(path.exists() for path in desktop._entry())
    versions.remove(aegia.place, data)
    assert aegia.calls[-1] == "remove" and not any(path.exists() for path in desktop._entry())
    # The helper waits for the program that asked for it.
    code = ("import sys, time; from pathlib import Path; from aegia_plugin.install import versions; "
            f"versions.sweep(Path({str(aegia.home)!r}), {data}); time.sleep(0.5); print(Path({str(aegia.home)!r}, 'venv').is_symlink())")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "True", done.stderr
    deadline = time.monotonic() + 20
    gone = aegia.home if data else aegia.home / "versions"
    while gone.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.2)
    assert not gone.exists() and beside.read_text() == "mine"
    if not data:
        assert (aegia.home / "memories/USER.md").read_text() == "Ana" and (aegia.home / ".env").exists() and list((aegia.home / "saved").iterdir())
        assert versions.current(aegia.home) is None and homes.state(aegia.home) == "ready" and not (aegia.home / "venv").is_symlink()


def test_a_home_put_together_by_hand_is_never_removed(aegia, tmp_path):
    (aegia.home / "place.json").unlink()
    with pytest.raises(ValueError):
        versions.remove(aegia.place, True)
    assert "remove" not in aegia.calls and homes.Place.load(aegia.home) is None


# --- The page


@asynccontextmanager
async def opened(aegia, monkeypatch, offer=None):
    telegram, site = first.Telegram(), {"latest.json": offer}

    async def files(request):
        body = site.get(request.match_info["name"])
        return web.Response(status=404) if body is None else web.Response(body=body if isinstance(body, bytes) else json.dumps(body).encode())

    outside = web.Application()
    outside.add_routes([web.post("/bot{token}/{method}", telegram), *first.fake_openrouter.routes(), web.get("/{name}", files)])
    async with TestServer(outside, host="127.0.0.1") as server:
        base = f"http://127.0.0.1:{server.port}"
        monkeypatch.setenv("AEGIA_SITE", base)
        aegia.place = homes.Place(aegia.home, 8790, 8791, telegram=base, openrouter=base + "/llm/v1")
        here = settings.Settings(aegia.place, sign_in=base + "/stand-auth")
        here.site = site
        ready = asyncio.get_running_loop().create_future()
        serving = asyncio.create_task(page.serve(here, lambda url: (settings.remember(aegia.home, url), ready.set_result(url))))
        link = await ready
        origin = link.split("/?")[0]
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as browser:
            async def call(path, body=None):
                how = browser.get(origin + path) if body is None else browser.post(origin + path, json=body, headers={"Origin": origin})
                async with how as answer:
                    return answer.status, await answer.json() if answer.content_type == "application/json" else await answer.text()

            async def do(name, body=None):
                """One thing the owner asks for, to its end."""
                status, answer = await call("/task/" + name + "?lang=en", body or {})
                if status == 200:
                    await until(lambda: not here.busy)
                return status, answer
            await call("/?k=" + here.key)
            try:
                yield here, telegram, call, do
            finally:
                serving.cancel()
                await asyncio.gather(serving, return_exceptions=True)


def test_the_page_tells_how_she_is_and_keeps_the_keys(aegia, monkeypatch):
    async def run():
        async with opened(aegia, monkeypatch) as (here, telegram, call, do):
            text = json.dumps((await call("/state"))[1])
            now = json.loads(text)["settings"]
            assert KEY not in text and now["well"] is True and now["version"] == "0.1.0" and now["back"] is None
            assert (now["access"], now["model"], now["per_day"], now["free"]) == ("openrouter", MODEL, "4", False)
            assert (await call("/finish", {}))[0] == 404  # the setup's own button is not here
            assert (await do("restart"))[0] == 200 and aegia.calls == ["stop", "start 0.1.0"]
            assert (await do("_started"))[0] == (await do("drop", {"channel": CHAT}))[0] == 400
            settings.remember(aegia.home, "http://127.0.0.1:1/?k=other")
            other = json.loads((aegia.home / settings.PAGE).read_text())
            (aegia.home / settings.PAGE).write_text(json.dumps({**other, "pid": os.getppid()}))
            assert "out of date" in (await do("restart"))[1]["trouble"]
    asyncio.run(run())


def test_the_owner_changes_the_ceiling_the_place_and_back(aegia, monkeypatch):
    async def run():
        async with opened(aegia, monkeypatch) as (here, telegram, call, do):
            assert (await do("brain", {"access": "openrouter", "model": MODEL, "per_day": "0.001"}))[0] == 400 and not aegia.calls
            assert (await do("brain", {"access": "openrouter", "model": MODEL, "per_day": "9"}))[0] == 200
            assert limits.settings(aegia.home / "limits.yaml").per_day == Decimal("9") and aegia.calls == ["stop", "start 0.1.0"]
            assert (await do("telegram"))[0] == 400
            await call("/bot", {"token": TOKEN})
            telegram.say("/start " + here.link.split("start=")[1])
            await until(lambda: here.owner)
            assert (await do("telegram"))[0] == 200
            seen = (await call("/state"))[1]
            assert seen["telegram"] and seen["chat"] and seen["settings"]["told"] == "telegram" and seen["bot"] is None
            assert telegram.sent[0]["chat_id"] == OWNER and "Aegia" in telegram.sent[0]["text"]
            assert (await do("drop", {"channel": CHAT}))[0] == 200 and not (await call("/state"))[1]["chat"]
    asyncio.run(run())


STRONG = "openai/gpt-6.3-astra"


@pytest.mark.parametrize("lang", ["ru", "en", "es"])
def test_the_owner_picks_a_strong_model_and_helpers_and_sees_prices(aegia, monkeypatch, lang):
    async def run():
        async with opened(aegia, monkeypatch) as (here, telegram, call, do):
            homes.change_model(choice(per_day=Decimal("40")), aegia.place)
            await asyncio.to_thread(here.look_at_home)
            seen = (await call("/state"))[1]["settings"]
            assert (seen["extras"]["strong"], seen["extras"]["share"]) == ("", "0.5") and set(seen["extras"]["helpers"].values()) == {""}
            assert {row["id"]: row["cost"] > 0 for row in (await call("/models", {"private": True}))[1]["models"]} == {MODEL: True, STRONG: True}
            assert {"page_helper_" + name for name in seen["extras"]["helpers"]} <= set(words.page(lang))

            def wish(**extras):
                return {"access": "openrouter", "model": MODEL, "per_day": "40", "extras": {"strong": "", "share": "0.5", "helpers": {}, **extras}}

            async def refused(**extras):
                status, answer = await call(f"/task/brain?lang={lang}", wish(**extras))
                assert status == 400 and not aegia.calls
                return answer["trouble"]
            say = words.speaker(lang)
            assert await refused(strong=MODEL) == say("trouble_strong_same")
            assert await refused(strong="nobody/none") == say("trouble_extra_refused", model="nobody/none")
            assert await refused(helpers={"pictures": MODEL}) == say("trouble_extra_blind", model=MODEL)
            assert await refused(share="9") == await refused(strong=None) == say("trouble_model_first")

            assert (await do("brain", wish(strong=STRONG, share="0.75", helpers={"titles": STRONG, "guard": STRONG, "nonsense": STRONG})))[0] == 200
            now, seen = homes.read_config(aegia.home), (await call("/state"))[1]["settings"]
            assert aegia.calls == ["stop", "start 0.1.0"] and seen["told"] == "brain"
            assert strong.settings(now) == strong.Strong(STRONG, Decimal("0.75")) and strong.TOOLSET in now["platform_toolsets"][CHAT]
            assert {name for name, slot in now["auxiliary"].items() if isinstance(slot, dict) and slot["model"] == STRONG} == {"title_generation", "aegia_reviewer", "approval"}
            assert yaml.safe_load((aegia.home / "reviewer.yaml").read_text())["reviewer"]["model"] == STRONG
            assert {name for name, model in seen["extras"]["helpers"].items() if model} == {"titles", "guard"}

            # Another ceiling keeps them; one too small for them is refused and says which model it is about.
            assert (await do("brain", {"access": "openrouter", "model": MODEL, "per_day": "50"}))[0] == 200
            assert strong.settings(homes.read_config(aegia.home)).model == STRONG
            assert homes.helpers(homes.read_config(aegia.home))["titles"] == STRONG
            floor = (await here.terms(STRONG, True))["floor"]
            status, answer = await do("brain", {"access": "openrouter", "model": MODEL, "per_day": f"{floor}"})
            assert status == 400 and STRONG in answer["trouble"]

            assert (await do("brain", wish(helpers={"titles": "", "guard": ""})))[0] == 200
            now = homes.read_config(aegia.home)
            assert strong.settings(now) is None and strong.TOOLSET not in now["platform_toolsets"][CHAT] and set(homes.helpers(now).values()) == {""}
    asyncio.run(run())


def test_the_strong_model_leaves_with_its_service_and_with_paid_models(aegia):
    def chosen():
        homes.change_model(choice(), aegia.place)
        homes.change_extras(aegia.place, STRONG, Decimal("0.5"), {"titles": STRONG})
        return homes.read_config(aegia.home)

    assert strong.settings(chosen())
    for wish, keep in ((choice(access="chatgpt"), True), (choice(per_day=page.NOTHING), False), (choice(model=STRONG), True)):
        chosen()
        homes.change_model(wish, aegia.place, keep)
        now = homes.read_config(aegia.home)
        assert strong.settings(now) is None and strong.TOOLSET not in now["platform_toolsets"][CHAT]
        assert now["auxiliary"]["title_generation"]["model"] == wish.model


def test_a_helper_the_owner_sent_elsewhere_is_left_alone(aegia):
    now = homes.read_config(aegia.home)
    now["auxiliary"]["curator"] = {"provider": "ollama", "model": "own", "base_url": "http://127.0.0.1:11434/v1"}
    homes.private(aegia.home / "config.yaml", homes._yaml(now))
    homes.private(aegia.home / "limits.yaml", 'limits: {"enabled": true, "per_day": "4", "on_limit": "stop", "models": ["%s"]}\n' % MODEL)
    homes.change_extras(aegia.place, "", strong.HALF, {"learning": STRONG})
    now = homes.read_config(aegia.home)
    assert now["auxiliary"]["curator"]["model"] == "own" and now["auxiliary"]["background_review"]["model"] == STRONG
    assert limits.settings(aegia.home / "limits.yaml").models == (MODEL, STRONG)


def test_settings_she_does_not_start_with_are_taken_back(aegia, monkeypatch):
    async def run():
        async with opened(aegia, monkeypatch) as (here, telegram, call, do):
            before = {name: (aegia.home / name).read_text() for name in ("config.yaml", ".env", "limits.yaml", "reviewer.yaml")}
            starts = []

            def start(home):
                starts.append(limits.settings(home / "limits.yaml").per_day)
                if len(starts) == 1:
                    raise services.NotStarted("", "x")

            monkeypatch.setattr(versions, "start", start)
            await do("brain", {"access": "openrouter", "model": MODEL, "per_day": "9"})
            assert starts == [Decimal("9"), Decimal("4")] and "previous ones are back" in (await call("/state?lang=en"))[1]["failed"]
            assert {name: (aegia.home / name).read_text() for name in before} == before
    asyncio.run(run())


def offered(number, archive=b"x", **changes):
    return {"version": number, "sha256": hashlib.sha256(archive).hexdigest(), "news": {"ru": "Быстрее.", "en": "Faster."}, **changes}


@pytest.mark.parametrize("offer", [None, [], {"version": "9.9.9"}, offered("../../x"), offered("9.9.9", sha256="00"), offered("9.9.9", news="x")])
def test_an_unreadable_offer_is_no_offer(aegia, monkeypatch, offer):
    async def run():
        async with opened(aegia, monkeypatch, offer) as (here, telegram, call, do):
            status, answer = await do("check")
            assert status == 400 and "cannot be checked" in answer["trouble"] and (await do("update"))[0] == 400
    asyncio.run(run())


@pytest.mark.parametrize("number", ["0.1.0", "0.0.9"])
def test_nothing_older_is_offered(aegia, monkeypatch, number):
    async def run():
        async with opened(aegia, monkeypatch, offered(number)) as (here, telegram, call, do):
            assert (await do("check"))[0] == 200 and (await call("/state"))[1]["settings"]["offer"]["version"] is None
            assert (await do("update"))[0] == 400
    asyncio.run(run())


def archive_of(tmp_path, number):
    import tarfile

    inside = tmp_path / "pack/aegia"
    (inside / "requirements").mkdir(parents=True)
    (inside / "pyproject.toml").write_text(f'[project]\nversion = "{number}"\n')
    with tarfile.open(tmp_path / "a.tar.gz", "w:gz") as packed:
        packed.add(inside, "aegia")
    return (tmp_path / "a.tar.gz").read_bytes()


@pytest.mark.parametrize("fault", ["", "changed", "other number", "not built"])
def test_an_update_from_the_site(aegia, monkeypatch, tmp_path, fault):
    body = archive_of(tmp_path, "0.1.5" if fault == "other number" else "0.2.0")

    def build(home, name, told):
        told("part", 40)
        if fault == "not built":
            raise versions.Trouble("update_build")
        (home / "versions" / name / "venv").mkdir()
        (home / "versions" / name / bring.BUILT).write_text('{"hermes": "hermes-a"}')

    real = bring.fetch  # the site of this test is this computer
    monkeypatch.setattr(bring, "fetch", lambda address, target, sha256=None: bring._fetch(address, target, sha256) if fault != "changed"
                        else real("https://127.0.0.1:1/none", target, sha256))
    monkeypatch.setattr(bring.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(versions, "build", build)

    async def run():
        async with opened(aegia, monkeypatch, offered("0.2.0", body)) as (here, telegram, call, do):
            here.site["aegia-0.2.0.tar.gz"] = body
            await do("check")
            offer = (await call("/state?lang=es"))[1]["settings"]["offer"]
            assert offer == {"version": "0.2.0", "news": "Faster."}
            assert (await do("update"))[0] == 200
            seen = (await call("/state?lang=en"))[1]
            if fault:
                assert "works as before" in seen["failed"] and not aegia.calls and versions.current(aegia.home) == "0.1.0"
            else:
                assert seen["failed"] is None and seen["settings"]["version"] == "0.2.0" and seen["settings"]["back"] == "0.1.0"
                assert (await do("back"))[0] == 200 and versions.current(aegia.home) == "0.1.0"
    asyncio.run(run())


def test_the_installer_started_again_updates_or_brings_her_back(aegia, monkeypatch):
    own = version(aegia.home, "0.2.0")
    monkeypatch.setattr(sys, "prefix", str(own / "venv"))

    async def run():
        here = settings.Settings(aegia.place)
        here.begin(*await here.works_of_installer())
        await until(lambda: not here.busy)
        assert here.told == "update" and versions.current(aegia.home) == "0.2.0"
        (aegia.home / "venv").unlink()
        here = settings.Settings(aegia.place)
        here.begin(*await here.works_of_installer())
        await until(lambda: not here.busy)
        assert here.told == "return" and versions.current(aegia.home) == "0.2.0"
    asyncio.run(run())


def test_every_word_of_the_settings_exists():
    table, script = words._table(), (ROOT / "install/page.js").read_text()
    source = (ROOT / "install/settings.py").read_text() + (ROOT / "install/versions.py").read_text()
    tasks = set(re.findall(r"def _works_(\w+)", source)) - {"remove"} | {"return"}
    assert {"brain", "telegram", "update", "back"} <= tasks
    wanted = {"page_told_" + name for name in tasks} | {f"page_step_{name}" for name in re.findall(r'"(\w+)": \w+_?\b', source) if "page_step_" + name in table}
    wanted |= {f"page_step_{name}" for name in ("download", "build", "switch", "stop", "files", "home", "services", "hello")}
    wanted |= {"trouble_" + name for name in re.findall(r'Trouble\("(\w+)"\)', source)} | {"trouble_update_net", "trouble_update_space"}
    wanted |= {"trouble_" + name for name in re.findall(r'Trouble\("(\w+)", ', source)}
    wanted |= {"page_helper_" + name for name in (*homes.HELPERS, "others")}
    for name in re.findall(r'\["(\w+)", \{', script) + ["back_forgets", "back"]:
        wanted |= {f"page_{name}_sure", f"page_{name}_how"}
    assert not wanted - set(table)
    assert set(re.findall(r'_works_(\w+)', source)) >= set(re.findall(r'begin\("(\w+)"', script)) - {"check"}
