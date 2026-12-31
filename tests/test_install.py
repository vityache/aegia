"""First installation: who becomes the owner, what is written, what is brought over and what never leaves its place."""

import asyncio
from contextlib import asynccontextmanager
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

from aiohttp import ClientSession, CookieJar, web
from aiohttp.test_utils import TestServer
import pytest
import yaml

from aegia_plugin.core import budget_adapter, direct_plans, limits, openrouter_route, plans
from aegia_plugin.install import home as homes, move, page, services, words

ROOT = Path(__file__).resolve().parents[1]
STAND = ROOT / "scripts" / "stand"
sys.path.insert(0, str(STAND))
import fake_nous  # noqa: E402
import fake_openai  # noqa: E402
import fake_plans  # noqa: E402
import fake_openrouter  # noqa: E402

TOKEN = "1234567:AAEstandonlystandonlystandonlystand0"
MODEL = "anthropic/claude-sonnet-5.6"
OWNER = 777001


def choice(**changes):
    return homes.Choice(**{"token": TOKEN, "owner": OWNER, "key": fake_openrouter.KEY, "model": MODEL, "per_day": Decimal("4"),
                           "language": "es", "timezone": "Europe/Madrid", **changes})


@pytest.fixture
def new_home(tmp_path, monkeypatch):
    home = tmp_path / "new" / ".aegia"
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "new")  # the programs menu is the owner's too
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


# --- The home


def test_the_new_home_is_private_and_complete(new_home):
    homes.write(choice(), homes.Place(new_home, 8790))
    assert homes.state(new_home) == "unfinished"
    for path in (".env", ".secrets/openrouter.key", ".secrets/adapter.key", "config.yaml", "limits.yaml", "SOUL.md"):
        assert stat.S_IMODE((new_home / path).stat().st_mode) == 0o600, path
    settings = limits.settings(new_home / "limits.yaml")
    assert settings.enabled and settings.on_limit == "stop" and settings.zdr
    assert (settings.per_day, settings.timezone) == (Decimal("4"), "Europe/Madrid")
    assert settings.models is None and settings.max_price is None and settings.per_month is None
    config = yaml.safe_load((new_home / "config.yaml").read_text())
    assert config["plugins"]["entries"]["aegia"]["settings"]["pilot"]["owners"] == [OWNER]
    assert config["security"]["allow_lazy_installs"] is False and config["display"]["language"] == "es"
    local, real = ((new_home / ".secrets" / name).read_text().strip() for name in ("adapter.key", "openrouter.key"))
    assert local != real == fake_openrouter.KEY
    # The real key lies in one file. Hermes itself knows only the local one.
    holders = {path.relative_to(new_home).as_posix() for path in new_home.rglob("*") if path.is_file() and real in path.read_text(errors="ignore")}
    assert holders == {".secrets/openrouter.key"}


def test_every_paid_call_of_hermes_goes_through_the_ceiling():
    from hermes_cli.config import DEFAULT_CONFIG

    config = homes.config(choice(), homes.Place(Path("/nowhere"), 8790))
    slots = {name for name, slot in DEFAULT_CONFIG["auxiliary"].items() if isinstance(slot, dict) and "provider" in slot}
    assert slots and slots < set(config["auxiliary"])
    addresses = [config["model"]["base_url"], config["providers"]["openrouter"]["base_url"],
                 *(slot["base_url"] for slot in config["auxiliary"].values() if isinstance(slot, dict))]
    assert all(address.startswith("http://127.0.0.1:8790/llm/") for address in addresses)
    disabled = set(config["plugins"]["disabled"])
    assert not disabled & homes.USED and {"platforms/discord", "web/exa"} <= disabled


def test_a_browser_chat_on_a_chatgpt_plan_needs_neither_telegram_nor_a_key(new_home):
    from hermes_cli.config import DEFAULT_CONFIG

    homes.write(homes.Choice(access="chatgpt", model="gpt-6.2-sol", language="ja"), homes.Place(new_home, 8790, 8791))
    config = yaml.safe_load((new_home / "config.yaml").read_text())
    assert list(config["platforms"]) == list(config["platform_toolsets"]) == ["aegia_chat"]
    assert config["platforms"]["aegia_chat"]["extra"]["port"] == 8791
    slots = {name for name, slot in DEFAULT_CONFIG["auxiliary"].items() if isinstance(slot, dict) and "provider" in slot}
    routes = [config["model"], *config["providers"].values(), *(config["auxiliary"][name] for name in slots)]
    assert all(route["base_url"].startswith("http://127.0.0.1:8790/llm/") for route in routes)
    assert {route.get("provider", "chatgpt-plan") for route in routes} == set(config["providers"]) == {"chatgpt-plan"}
    env = (new_home / ".env").read_text()
    assert "TELEGRAM" not in env and "OPENROUTER" not in env and "AEGIA_CHAT_ALLOWED_USERS=1\n" in env
    assert not (new_home / ".secrets/openrouter.key").exists() and not limits.settings(new_home / "limits.yaml").enabled
    entry = (new_home.parent / ".local/share/applications/aegia.desktop").read_text()
    assert str(new_home) in entry and (new_home.parent / ".local/share/icons/hicolor/256x256/apps/aegia.png").exists()


def test_grok_is_asked_by_hermes_itself_and_only_the_door_is_ours(new_home):
    from hermes_cli.config import DEFAULT_CONFIG

    homes.write(homes.Choice(access="grok", model="grok-4.7", chat=True), homes.Place(new_home, 8790, 8791))
    config = yaml.safe_load((new_home / "config.yaml").read_text())
    slots = {name for name, slot in DEFAULT_CONFIG["auxiliary"].items() if isinstance(slot, dict) and "provider" in slot}
    routes = [config["model"], *(config["auxiliary"][name] for name in slots)]
    assert {route["provider"] for route in routes} == {"xai-oauth"} and not any("base_url" in route for route in routes)
    pilot = config["plugins"]["entries"]["aegia"]["settings"]["pilot"]
    assert (pilot["plan"], pilot["door"]) == ("grok", 8790)
    # The spend report is written by Hermes's own hooks here, not by an adapter the requests never pass.
    assert "AEGIA_BUDGET_SOURCE" not in (new_home / ".env").read_text()
    assert not limits.settings(new_home / "limits.yaml").enabled


def test_nous_portal_works_under_the_owners_ceiling(new_home):
    homes.write(homes.Choice(access="nous", model=MODEL, per_day=Decimal("2"), chat=True, zdr=False), homes.Place(new_home, 8790, 8791))
    config = yaml.safe_load((new_home / "config.yaml").read_text())
    assert config["model"]["provider"] == "nous-plan" and config["model"]["base_url"] == "http://127.0.0.1:8790/llm/v1"
    assert config["auxiliary"]["compression"]["base_url"] == "http://127.0.0.1:8790/llm/task/compression/v1"
    settings = limits.settings(new_home / "limits.yaml")
    assert settings.enabled and settings.per_day == Decimal("2") and not settings.zdr
    assert "AEGIA_BUDGET_SOURCE=adapter\n" in (new_home / ".env").read_text()


@pytest.mark.parametrize("access", list(homes.ACCESS))
def test_hermes_resolves_every_access_without_guessing(new_home, access, monkeypatch):
    """The name in the config must lead where we mean: Hermes keeps some names for itself."""
    homes.write(choice(access=access), homes.Place(new_home, 8790))
    monkeypatch.setenv("AEGIA_BUDGET_ADAPTER_KEY", "local")
    from hermes_cli import runtime_provider

    if access == "grok":
        monkeypatch.setitem(runtime_provider.__dict__, "resolve_xai_oauth_runtime_credentials", lambda *_, **__: {
            "provider": "xai-oauth", "api_key": "token", "base_url": "https://cli-chat-proxy.grok.com/v1", "source": "hermes-auth-store"})
    if access == "minimax":
        from hermes_cli import auth
        monkeypatch.setattr(auth, "resolve_minimax_oauth_runtime_credentials", lambda *_, **__: {
            "provider": "minimax-oauth", "api_key": "token", "base_url": "https://api.minimax.io/anthropic", "source": "oauth"})
        monkeypatch.setitem(runtime_provider.__dict__, "resolve_minimax_oauth_runtime_credentials", auth.resolve_minimax_oauth_runtime_credentials)
    for line in (new_home / ".env").read_text().splitlines():
        monkeypatch.setenv(*line.split("=", 1))
    found = runtime_provider.resolve_runtime_provider(requested=homes.ACCESS[access][0])
    assert found["api_mode"] == homes.ACCESS[access][1]
    there = {"grok": "https://cli-chat-proxy.grok.com", "minimax": "https://api.minimax.io/anthropic",
             **{name: service.base for name, service in direct_plans.KEYS.items()}}  # another address of theirs may spend the wallet and not the plan
    assert found["base_url"].startswith(there.get(access, "http://127.0.0.1:8790/llm/v1"))
    if access in direct_plans.KEYS:
        assert found["api_key"] == fake_openrouter.KEY


def test_both_places_belong_to_the_same_owner(new_home):
    config = homes.config(choice(chat=True), homes.Place(new_home, 8790, 8791))
    assert list(config["platforms"]) == ["aegia_chat", "telegram"]
    assert config["platforms"]["aegia_chat"]["extra"]["owner"] == str(OWNER)
    assert list(homes.config(choice(chat=False), homes.Place(new_home, 8790))["platforms"]) == ["telegram"]


def test_an_existing_aegia_is_never_overwritten(new_home):
    homes.write(choice(), homes.Place(new_home, 8790))
    key = (new_home / ".secrets/adapter.key").read_text()
    homes.write(choice(per_day=Decimal("5")), homes.Place(new_home, 8791))  # the interrupted setup may be repeated
    assert (new_home / ".secrets/adapter.key").read_text() == key
    homes.finished(new_home)
    before = (new_home / "config.yaml").read_text()
    with pytest.raises(FileExistsError):
        homes.write(choice(model="openai/gpt-6.3-astra"), homes.Place(new_home, 8792))
    assert (new_home / "config.yaml").read_text() == before


def test_services_name_only_this_home_and_this_port(tmp_path, monkeypatch):
    monkeypatch.setattr(services, "folder", lambda: tmp_path)

    def chosen(**pilot):
        (tmp_path / "config.yaml").write_text(yaml.safe_dump({"plugins": {"entries": {"aegia": {"settings": {"pilot": pilot}}}}}))

    chosen(plan="chatgpt")
    services.write(homes.Place(tmp_path, 8795))
    plan = (tmp_path / services.ADAPTER).read_text()
    assert "--port 8795 --access chatgpt\n" in plan and "openrouter" not in plan and "adapter-key" in plan
    chosen()
    services.write(homes.Place(tmp_path, 8795))
    gateway, adapter = ((tmp_path / name).read_text() for name in (services.GATEWAY, services.ADAPTER))
    assert "http://127.0.0.1:8795/health" in gateway and "--port 8795\n" in adapter and "--upstream" not in adapter
    assert "LoadCredential=openrouter.key:" in adapter
    assert "HERMES_DISABLE_LAZY_INSTALLS=1" in gateway and "${CREDENTIALS_DIRECTORY}" in adapter
    assert str(Path.home()) not in gateway + adapter


@pytest.mark.parametrize("url", ["https://example.com/api", "http://127.0.0.1.example.com", "http://localhost:1", "http://a@127.0.0.1:1"])
def test_the_key_is_not_sent_to_another_address(url):
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        budget_adapter.local_upstream(url)


# --- Words


def test_words_are_complete_in_every_written_language():
    table = words._table()
    assert len(words.written()) >= 3
    for key, texts in table.items():
        assert set(texts) == set(words.written()), key
        assert len({frozenset(re.findall(r"\{(\w+)\}", text)) for text in texts.values()}) == 1, key
    html, script = ((ROOT / "install" / name).read_text() for name in ("page.html", "page.js"))
    used = set(re.findall(r'data-w="(\w+)"', html)) | set(re.findall(r'say\("(\w+)"[,)]', script))
    used |= {"step_" + name for name in page.STEPS} | {"move_" + name for name in ("memory", "manners", "skills", "jobs")}
    assert not {name for name in used if "page_" + name not in table}
    guides = set(re.findall(r"^  (\w+): \{ name:", script, re.M))
    assert len(guides) >= 5
    used |= {f"help_{name}_{part}" for name in guides for part in ("why", "price", "steps", "end")}
    used |= {f"help_{question}_{value}" for question, values in re.findall(r"(pay|like): \{ ([^}]+) \}", script[script.index("const HELP"):])
             for value in re.findall(r"(\w+):", values)}
    troubles = set(re.findall(r'Trouble\("(\w+)"', (ROOT / "install/page.py").read_text()))
    troubles = {name for name in troubles if not name.endswith("_")} | {"chatgpt_" + name for name in re.findall(
        r'NotSignedIn\("(\w+)"', (ROOT / "core/chatgpt.py").read_text())} | {"device_" + name for name in ("declined", "late", "no_plan", "failed")}
    assert not {name for name in troubles | {"token_refused", "bot_busy"} if "trouble_" + name not in table}


@pytest.mark.parametrize("header, lang", [("es-MX,es;q=0.9,en;q=0.8", "es"), ("zh-TW,zh;q=0.9", "zh-hant"), ("xx,ja;q=0.5", "ja"), ("", "en"), (None, "en")])
def test_the_browser_tells_the_language(header, lang):
    assert words.preferred(header) == lang


# --- The page


class Telegram:
    """Updates are handed out by offset, as the real one does."""

    def __init__(self):
        self.updates, self.sent, self.webhook, self.fail = [], [], "", {}

    def say(self, text, user=OWNER, kind="private"):
        self.updates.append({"update_id": len(self.updates) + 1, "message": {
            "text": text, "chat": {"id": user, "type": kind}, "from": {"id": user, "is_bot": False, "first_name": f"U{user}"}}})

    async def __call__(self, request):
        method, body = request.match_info["method"], await request.json()
        if request.match_info["token"] != TOKEN or method in self.fail:
            code = self.fail.get(method, 401)
            return web.json_response({"ok": False, "error_code": code}, status=code)
        if method == "getUpdates":
            await asyncio.sleep(0.01)
            result = [item for item in self.updates if item["update_id"] >= body["offset"]]
        elif method == "sendMessage":
            self.sent.append(body)
            result = {}
        else:
            result = {"getMe": {"username": "ana_bot"}, "getWebhookInfo": {"url": self.webhook}}[method]
        return web.json_response({"ok": True, "result": result})


@asynccontextmanager
async def opened(home, hermes, **changes):
    telegram, nous, plans, outside = Telegram(), fake_nous.Nous(), fake_plans.Plans(), web.Application()
    outside.add_routes([web.post("/bot{token}/{method}", telegram), *nous.routes(), *plans.routes(), *fake_openrouter.routes(), *fake_openai.OpenAI().routes()])
    async with TestServer(outside, host="127.0.0.1") as server:
        base = f"http://127.0.0.1:{server.port}"
        setup = page.Setup(home, hermes, telegram=base, openrouter=base + "/llm/v1", sign_in=base + "/stand-auth", openai=base, nous=base, direct=base + "/direct/v1",
                           **{"start": lambda place: None, "linger": lambda: True, **changes})
        setup.outside, setup.plans = nous, plans
        ready = asyncio.get_running_loop().create_future()
        serving = asyncio.create_task(page.serve(setup, ready.set_result))
        link = await ready
        origin = link.split("/?")[0]
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as browser:
            async def call(path, body=None, **headers):
                if body is None:
                    answer = await browser.get(origin + path, headers=headers)
                else:
                    answer = await browser.post(origin + path, json=body, headers={"Origin": origin, **headers})
                async with answer:
                    return answer.status, await answer.json() if answer.content_type == "application/json" else await answer.text()
            try:
                yield setup, telegram, call, link
            finally:
                serving.cancel()
                await asyncio.gather(serving, return_exceptions=True)


async def until(check):
    for _ in range(500):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("did not happen")


async def ready_to_finish(setup, telegram, call, link):
    await call(link.split(str(setup.port))[1])
    assert (await call("/bot", {"token": TOKEN}))[0] == 200
    telegram.say("/start " + setup.link.split("start=")[1])
    await until(lambda: setup.owner)
    assert (await call("/openrouter"))[0] == 200
    assert setup.api_key == fake_openrouter.KEY


def test_the_page_is_closed_to_everyone_else(new_home, tmp_path):
    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            assert (await call("/state"))[0] == (await call("/"))[0] == (await call("/?k=guess"))[0] == 403
            assert (await call(link.split(str(setup.port))[1]))[0] == 200
            assert (await call("/state"))[0] == 200
            assert (await call("/state", Host="evil.example"))[0] == 403
            assert (await call("/bot/forget", {}, Origin="http://evil.example"))[0] == 403
            await ready_to_finish(setup, telegram, call, link)
            seen = json.dumps(await call("/state")) + json.dumps(await call("/words"))
            assert TOKEN not in seen and fake_openrouter.KEY not in seen and "ana_bot" in seen
    asyncio.run(run())


def test_only_the_one_time_start_link_names_the_owner(new_home, tmp_path):
    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            await call(link.split(str(setup.port))[1])
            assert "BotFather" not in str(await call("/bot", {"token": "hello"}))
            assert setup.bot is None
            await call("/bot", {"token": TOKEN})
            code = setup.link.split("start=")[1]
            telegram.say("/start", 666)
            telegram.say("/start guess", 666)
            telegram.say("/start " + code, 667, "group")
            await asyncio.sleep(0.1)
            assert setup.owner is None
            telegram.say("/start " + code)
            await until(lambda: setup.owner)
            assert setup.owner == OWNER
    asyncio.run(run())


@pytest.mark.parametrize("webhook, fail, words_of", [("https://old", {}, "Hermes"), ("", {"getMe": 401}, "accept"), ("", {"getMe": 409}, "Hermes")])
def test_a_bot_in_use_or_unknown_is_explained(new_home, tmp_path, webhook, fail, words_of):
    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            telegram.webhook, telegram.fail = webhook, fail
            await call(link.split(str(setup.port))[1])
            status, answer = await call("/bot?lang=en", {"token": TOKEN})
            assert status == 400 and words_of in answer["trouble"] and setup.token is None
    asyncio.run(run())


def test_a_bot_without_botfather_still_waits_for_its_owner(new_home, tmp_path, monkeypatch):
    from hermes_cli import telegram_managed_bot

    monkeypatch.setattr(telegram_managed_bot, "POLL_INTERVAL", 0.01)

    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            setup.managed = setup.telegram
            await call(link.split(str(setup.port))[1])
            status, made = await call("/bot/new", {})
            assert status == 200 and made["link"].startswith("https://t.me/") and "<svg" in made["qr"]
            await until(lambda: setup.bot)
            assert setup.owner is None and setup.token == TOKEN
            telegram.say("/start " + setup.link.split("start=")[1])
            await until(lambda: setup.owner)
    asyncio.run(run())


def test_sign_in_answers_only_our_own_request(new_home, tmp_path):
    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, _, call, link):
            await call(link.split(str(setup.port))[1])
            await call("/openrouter/guess?code=stand-code")
            assert setup.api_key is None
            setup.sign_in_link()
            await call("/openrouter/guess?code=stand-code")
            assert setup.api_key is None and (await call("/state"))[1]["key_trouble"]
            await call("/openrouter")
            assert setup.api_key == fake_openrouter.KEY and (await call("/state"))[1]["key_trouble"] is None
    asyncio.run(run())


def test_finish_checks_the_ceiling_then_installs_and_greets(new_home, tmp_path):
    started = []

    async def run():
        async with opened(new_home, tmp_path / "none", start=started.append) as (setup, telegram, call, link):
            wish = {"model": MODEL, "per_day": "4", "language": "es", "timezone": "Europe/Madrid", "telegram": True}
            await call(link.split(str(setup.port))[1])
            assert (await call("/finish", wish))[0] == 400 and (await call("/finish", {**wish, "telegram": False}))[0] == 400
            await ready_to_finish(setup, telegram, call, link)
            listed = (await call("/models", {}))[1]
            assert {row["id"] for row in listed["models"]} >= {row["id"] for row in listed["picks"]} and listed["picks"]
            floor = (await call("/model", {"model": MODEL}))[1]["floor"]
            for amount in ("", "-1", "nan", "много", str(floor / 2)):
                assert (await call("/finish", {**wish, "per_day": amount}))[0] == 400, amount
            assert not new_home.joinpath("config.yaml").exists()
            assert (await call("/finish", {**wish, "per_day": "4,5"}))[0] == 200
            await until(lambda: setup.done or setup.failed)
            assert setup.done and started[0].home == new_home and homes.state(new_home) == "ready"
            assert limits.settings(new_home / "limits.yaml").per_day == Decimal("4.5")
            assert telegram.sent[0]["chat_id"] == OWNER and "Soy Aegia" in telegram.sent[0]["text"] and "4.5" in telegram.sent[0]["text"]
    asyncio.run(run())


def test_a_newcomer_with_chatgpt_types_nothing_at_all(new_home, tmp_path):
    from aegia_plugin.chat import journal

    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            await call(link.split(str(setup.port))[1])
            wish = {"chat": True, "access": "chatgpt", "model": "gpt-6.2-sol", "language": "es"}
            assert (await call("/finish", wish))[0] == (await call("/chatgpt/models"))[0] == 400
            await call("/auth/callback?state=guess&code=guess")
            seen = (await call("/state"))[1]
            assert seen["plan"] is None and seen["plan_trouble"]
            assert (await call("/chatgpt"))[0] == 200  # to OpenAI and back
            seen = (await call("/state"))[1]
            assert seen["plan"] == {"email": "ana@example.com"} and seen["plan_trouble"] is None
            assert "stand-access" not in json.dumps(seen) and "stand-refresh" not in json.dumps(seen)
            assert [row["id"] for row in (await call("/chatgpt/models"))[1]["models"]] == ["gpt-6.2-sol", "gpt-6.3-astra"]
            assert (await call("/finish", {**wish, "model": "secret"}))[0] == 400
            assert (await call("/finish", wish))[0] == 200
            await until(lambda: setup.done or setup.failed)
            assert setup.done and not telegram.sent
            first, = journal.Journal(new_home / "plugin-data/aegia/chat").last()
            assert "Soy Aegia" in first["text"] and "ChatGPT" in first["text"] and not first["mine"]
            assert (await call("/chat"))[0] == 503  # nothing was started here, and the page says so
    asyncio.run(run())


@pytest.fixture
def portal(monkeypatch):
    """The page sets these for a rehearsal; the test gives them back."""
    for name in ("HERMES_PORTAL_BASE_URL", "NOUS_INFERENCE_BASE_URL"):
        monkeypatch.setenv(name, "")


def test_nous_portal_is_connected_by_a_short_code(new_home, tmp_path, portal):
    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            await call(link.split(str(setup.port))[1])
            wish = {"chat": True, "access": "nous", "model": MODEL, "language": "es", "per_day": "2"}
            assert (await call("/finish", wish))[0] == (await call("/models", {"access": "nous"}))[0] == 400
            assert (await call("/device/other"))[0] == 503
            status, page_there = await call("/device/nous")
            assert status == 200 and page_there == "Confirmed"
            await until(lambda: setup.devices["nous"].signed_in and not setup.devices["nous"].code)
            seen = (await call("/state"))[1]
            assert seen["devices"]["nous"]["signed"] and not seen["devices"]["grok"]["signed"]
            assert "stand-nous" not in json.dumps(seen)
            setup.devices["nous"].code = "WAIT"  # signing in once more: the old sign-in does not pass for the new one
            assert not (await call("/state"))[1]["devices"]["nous"]["signed"]
            setup.devices["nous"].code = None
            listed = (await call("/models", {"access": "nous"}))[1]
            assert {row["id"] for row in listed["models"]} == {MODEL, "openai/gpt-6.3-astra"} and listed["picks"]
            assert (await call("/finish", wish))[0] == 200
            await until(lambda: setup.done or setup.failed)
            assert setup.done, setup.failed
            assert not limits.settings(new_home / "limits.yaml").zdr  # nothing is promised that the Portal does not say
            assert "refresh_token" in (new_home / "auth.json").read_text()
    asyncio.run(run())


def test_a_declined_code_is_told_and_may_be_asked_again(new_home, tmp_path, portal, monkeypatch):
    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            await call(link.split(str(setup.port))[1])
            for refused, words_of in (("access_denied", "cancelled"), ("expired_token", "expired")):
                setup.outside.changes["confirm"] = refused
                await call("/device/nous")
                await until(lambda: setup.devices["nous"].trouble)
                assert words_of in (await call("/state?lang=en"))[1]["devices"]["nous"]["trouble"]
            setup.outside.changes.clear()
            await call("/device/nous")
            await until(lambda: setup.devices["nous"].signed_in and not setup.devices["nous"].code)
            assert (await call("/state"))[1]["devices"]["nous"]["trouble"] is None
    asyncio.run(run())


def test_a_grok_plan_that_admits_no_other_programs_is_told_at_once(new_home, tmp_path, monkeypatch):
    from aegia_plugin.core import device_sign_in
    from hermes_cli import models

    admitted, asked = [False, True], []

    async def admits(model):
        asked.append(model)
        return admitted.pop(0)

    monkeypatch.setattr(device_sign_in, "grok_admits", admits)
    monkeypatch.setattr(models, "provider_model_ids", lambda _: ["grok-4.5", "grok-4.20-multi-agent", "grok-4.7", "grok-build-1"])

    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            await call(link.split(str(setup.port))[1])
            assert (await call("/grok/models"))[0] == 400 and not asked
            monkeypatch.setattr(device_sign_in.SignIn, "signed_in", property(lambda self: True))
            status, answer = await call("/grok/models?lang=en")
            assert status == 400 and "does not admit" in answer["trouble"]
            assert [row["id"] for row in (await call("/grok/models"))[1]["models"]] == ["grok-4.7", "grok-4.5"]
            assert asked == ["grok-4.7", "grok-4.7"]
            assert (await call("/finish", {"chat": True, "access": "grok", "model": "grok-4.7", "language": "es"}))[0] == 200
            await until(lambda: setup.done or setup.failed)
            assert setup.done, setup.failed
    asyncio.run(run())


@pytest.mark.parametrize("service, first", [("mistral", "mistral-large-latest"), ("zai", "glm-5.4"), ("opencode", "kimi-k3"),
                                            ("qwen", "auto"), ("deepseek", "deepseek-flash")])
def test_a_plan_with_a_key_is_checked_before_it_is_kept(new_home, tmp_path, service, first):
    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            await call(link.split(str(setup.port))[1])
            wish = {"chat": True, "access": service, "model": first, "language": "es"}
            assert (await call(f"/{service}/models"))[0] == (await call("/finish", wish))[0] == 400
            for key, words_of in (("", "whole key"), ("two words and more of them", "whole key"), ("a-key-nobody-knows-0000", "did not accept")):
                status, answer = await call(f"/key/{service}?lang=en", {"key": key})
                assert status == 400 and words_of in answer["trouble"], key
            missing = "balance is empty" if service == "deepseek" else "no plan"
            for change, words_of in (({"wallet": True}, missing), ({"status": 402}, missing), ({"status": 500}, "later")):
                setup.plans.changes = change
                status, answer = await call(f"/key/{service}?lang=en", {"key": fake_plans.KEY})
                assert status == 400 and words_of in answer["trouble"], change
            assert (await call("/state"))[1]["keys"] == []
            setup.plans.changes = {"status": 429}  # today's share is spent, and the plan is there
            assert (await call(f"/key/{service}", {"key": f" {fake_plans.KEY}\n"}))[0] == 200
            seen = (await call("/state"))[1]
            assert seen["keys"] == [service] and fake_plans.KEY not in json.dumps(seen)
            listed = [row["id"] for row in (await call(f"/{service}/models"))[1]["models"] if not row["more"]]
            assert listed[0] == first and not {"mistral-medium-latest", "mistral-ocr-latest", "glm-5v-turbo", "gpt-6-luna", "minimax-m4", "qwen3-vl-plus"} & set(listed)
            assert (await call("/finish", wish))[0] == 200
            await until(lambda: setup.done or setup.failed)
            assert setup.done, setup.failed
            holders = {path.name for path in new_home.rglob("*") if path.is_file() and fake_plans.KEY in path.read_text(errors="ignore")}
            assert holders == {".env"} and stat.S_IMODE((new_home / ".env").stat().st_mode) == 0o600
    asyncio.run(run())


def test_an_experienced_owner_takes_any_model_that_talks(new_home, tmp_path):
    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            await call(link.split(str(setup.port))[1])
            assert (await call("/key/mistral", {"key": fake_plans.KEY}))[0] == 200
            rows = {row["id"]: row for row in (await call("/mistral/models"))[1]["models"]}
            # What we suggest stands apart from the rest; what cannot talk or is leaving is not offered at all.
            assert not rows["mistral-large-latest"]["more"] and not {"mistral-ocr-latest", "mistral-medium-3-5", "mistral-large-4-0"} & set(rows)
            assert (await call("/key/qwen", {"key": fake_plans.KEY}))[0] == 200
            rest = [row["id"] for row in (await call("/qwen/models"))[1]["models"] if row["more"]]
            wish = {"chat": True, "access": "qwen", "model": rest[0], "language": "en"}
            setup.plans.changes = {"status": 400}
            status, answer = await call("/finish?lang=en", wish)
            assert status == 400 and rest[0] in answer["trouble"]
            setup.plans.changes = {}
            assert (await call("/finish", wish))[0] == 200
            assert setup.plans.asked[-1]["model"] == rest[0]
            await until(lambda: setup.done or setup.failed)
            assert setup.done, setup.failed
    asyncio.run(run())


def test_a_time_zone_gives_a_first_guess_of_the_country(tmp_path, monkeypatch):
    assert [page.country(zone) for zone in ("Europe/Madrid", "Asia/Kolkata", "America/Sao_Paulo", "Asia/Yekaterinburg")] == ["ES", "IN", "BR", "RU"]
    assert page.country("Nowhere/Land") is page.country(None) is None
    monkeypatch.setattr(page.zoneinfo, "TZPATH", (str(tmp_path),))
    monkeypatch.setattr(page.importlib.util, "find_spec", lambda name: None)
    assert page.country("Europe/Madrid") is None  # nothing to look in: the owner chooses without a guess


def test_every_way_to_pay_leads_to_steps_that_are_written():
    page_js, said = (Path(page.__file__).parent / "page.js").read_text(), words.page("en")
    guides = set(re.findall(r"^  (\w+): \{ name:", page_js, re.M))
    ways = dict(re.findall(r"(\w+): \"(\w*)!?\"", re.search(r"const WAYS = \{(.*?)\};", page_js, re.S)[1]))
    assert guides and set(filter(None, ways.values())) <= guides
    for guide in guides:
        steps = said[f"page_help_{guide}_steps"]
        assert all(said.get(f"page_help_{guide}_{part}") for part in ("why", "price", "end"))
        assert "{pay}" not in steps or said[f"page_help_{guide}_by"], guide
    places = re.findall(r"\b[A-Z]{2}\b", re.search(r"const CHATGPT = (.*?)// Only these", page_js, re.S)[1])
    assert len(places) == len(set(places))


def test_who_chose_a_service_we_no_longer_offer_keeps_it():
    """Released versions offered them. The list for new people is shorter, the working homes stay."""
    page_js = (Path(page.__file__).parent / "page.js").read_text()
    retired = json.loads(re.search(r"const RETIRED = (\[.*?\]);", page_js)[1])
    guides = re.search(r"const GUIDES = \{(.*?)\n\};", page_js, re.S)[1]
    for name in retired:
        assert name in homes.ACCESS and name in plans.PLANS and f"  {name}: {{" not in guides


@pytest.fixture
def talking_home(new_home):
    """A home whose plan is for conversations only."""
    homes.write(choice(access="qwen", model="auto"), homes.Place(new_home, 8790))
    homes.finished(new_home)
    return new_home


def _plan(monkeypatch, name):
    from aegia_plugin.core import pilot, timetable
    for module in (pilot, timetable):
        monkeypatch.setattr(module, "config", lambda: {"plan": name})


@pytest.mark.parametrize("plan", [name for name, plan in plans.PLANS.items() if plan.talk_only])
def test_a_plan_for_conversations_makes_no_task_for_the_model(plan, monkeypatch, new_home):
    from aegia_plugin.core import timetable
    from cron import jobs

    _plan(monkeypatch, plan)
    made = lambda **args: timetable.before_tool(tool_name=timetable.TOOL, args=args)
    for prompt in ("каждое утро присылай сводку", "resumen cada mañana", "每天早上发送摘要"):
        assert made(action="create", schedule="0 9 * * *", prompt=prompt)["action"] == "block"
    assert made(action="create", schedule="0 9 * * *", prompt="x", script="look.py")["action"] == "block"
    assert made(action="create", schedule="0 9 * * *", script="say.py", no_agent=True) is None
    assert made(action="list") is None and made(action="remove", job_id="x") is None
    with jobs.use_cron_store(new_home):
        job = jobs.create_job("x", "0 9 * * *", name="mine")
        pinned = jobs.create_job("x", "0 9 * * *", name="pinned", provider=homes.ACCESS[plan][0], model="m")
    for row in (job, pinned):
        assert made(action="resume", job_id=row["id"])["action"] == made(action="run", job_id=row["id"])["action"] == "block"
        assert made(action="update", job_id=row["id"], schedule="0 8 * * *")["action"] == "block"
        assert made(action="pause", job_id=row["id"]) is None
    _plan(monkeypatch, "opencode")
    assert made(action="create", schedule="0 9 * * *", prompt="x") is None


def test_hermes_itself_asks_nobody_for_a_task_on_such_a_plan(talking_home, monkeypatch, request):
    """A task made past Aegia, with a command or a file, must not reach the plan either. A ready text is still brought."""
    from cron import jobs, scheduler

    for line in (talking_home / ".env").read_text().splitlines():
        monkeypatch.setenv(*line.split("=", 1))
    (talking_home / "scripts").mkdir(exist_ok=True)
    (talking_home / "scripts/say.py").write_text("print('Пора пить чай')")
    import run_agent
    monkeypatch.setattr(run_agent, "AIAgent", lambda *_, **__: pytest.fail("the plan was asked"))
    # Hermes starts a gateway for a task it finds without one. It would outlive this test.
    from hermes_cli import gateway_runtime_start
    spawn, started = gateway_runtime_start.spawn_unmanaged_gateway, []
    monkeypatch.setattr(gateway_runtime_start, "spawn_unmanaged_gateway", lambda *args, **more: started.append(spawn(*args, **more)) or started[-1])
    request.addfinalizer(lambda: [(child.terminate(), child.wait(20)) for child in started])
    with jobs.use_cron_store(talking_home):
        task = jobs.create_job("digest", "0 9 * * *", name="digest", deliver="local")
        tea = jobs.create_job("", "0 9 * * *", name="tea", deliver="local", script="say.py", no_agent=True)
        assert scheduler.run_job(task)[0] is False
        done = scheduler.run_job(tea)
    assert done[0] is True and "Пора пить чай" in done[2]


def test_tasks_rest_while_the_plan_forbids_them_and_go_on_after_it(new_home):
    from aegia_plugin.core import timetable
    from cron import jobs

    place = homes.Place(new_home, 8790)
    homes.write(choice(access="opencode", model="kimi-k3"), place)
    homes.finished(new_home)
    with jobs.use_cron_store(new_home):
        mine, paused = (jobs.create_job("x", "0 9 * * *", name=name)["id"] for name in ("mine", "paused"))
        tea = jobs.create_job("", "0 9 * * *", name="tea", script="say.py", no_agent=True)["id"]
        jobs.pause_job(paused, "the owner said so")

    def awake():
        with jobs.use_cron_store(new_home):
            return {job["id"] for job in jobs.list_jobs()}

    homes.change_model(choice(access="qwen", model="auto"), place)
    config = yaml.safe_load((new_home / "config.yaml").read_text())
    assert config["cron"]["model_provider"] == timetable.NOBODY and config["curator"] == {"enabled": False}
    assert awake() == {tea}
    homes.change_model(choice(access="qwen", model="qwen4-max"), place)  # twice the same is once
    assert awake() == {tea}
    homes.change_model(choice(access="deepseek", model="deepseek-flash"), place)
    config = yaml.safe_load((new_home / "config.yaml").read_text())
    assert "model_provider" not in config["cron"] and "curator" not in config
    assert awake() == {tea, mine}


def test_a_free_trial_closes_every_paid_request(new_home, tmp_path, monkeypatch):
    async def terms(self, model, zdr, access):
        return {"cost": Decimal(0), "floor": Decimal("0.01")}

    monkeypatch.setattr(page.Setup, "terms", terms)

    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            await call(link.split(str(setup.port))[1])
            await call("/openrouter")
            assert (await call("/finish", {"chat": True, "model": "z/z:free", "per_day": "50"}))[0] == 200
            await until(lambda: setup.done or setup.failed)
            assert limits.settings(new_home / "limits.yaml").per_day == page.NOTHING
    asyncio.run(run())


@pytest.mark.parametrize("answers, status", [([429, 200], 200), ([429, 429], 400)])
def test_a_free_model_is_asked_before_anything_is_installed(new_home, tmp_path, monkeypatch, answers, status):
    asked, known, naps = [], fake_openrouter.routes, asyncio.sleep

    async def terms(self, model, zdr, access):
        return {"cost": Decimal(0), "floor": Decimal("0.01")}

    async def word(request):
        asked.append(await request.json())
        code = answers[len(asked) - 1]
        return web.json_response({"choices": []} if code == 200 else {"error": {"message": "busy"}}, status=code)

    monkeypatch.setattr(page.Setup, "terms", terms)
    monkeypatch.setattr(page.asyncio, "sleep", lambda seconds: naps(min(seconds, 0.01)))
    monkeypatch.setattr(fake_openrouter, "routes", lambda: [*known(), web.post("/llm/v1/chat/completions", word)])

    async def run():
        async with opened(new_home, tmp_path / "none") as (setup, telegram, call, link):
            await call(link.split(str(setup.port))[1])
            await call("/openrouter")
            seen, answer = await call("/model", {"model": "z/z:free", "private": True})
            assert seen == status and (status == 200 or answer["trouble"] == words.speaker("en")("trouble_free_busy"))
            assert len(asked) == len(answers) and asked[0]["provider"] == {"data_collection": "deny", "zdr": True}
    asyncio.run(run())


def test_a_service_that_fails_is_named_and_the_button_works_again(new_home, tmp_path):
    attempts = []

    def start(place):
        attempts.append(place)
        if len(attempts) == 1:
            raise services.NotStarted(services.GATEWAY)

    async def run():
        async with opened(new_home, tmp_path / "none", start=start) as (setup, telegram, call, link):
            await ready_to_finish(setup, telegram, call, link)
            wish = {"model": MODEL, "per_day": "4", "telegram": True}
            await call("/finish", wish)
            await until(lambda: setup.failed)
            state = (await call("/state?lang=en"))[1]
            assert services.GATEWAY in state["failed"] and state["steps"]["services"] == "failed" and not telegram.sent
            await call("/finish", wish)
            await until(lambda: setup.done)
            assert len(telegram.sent) == 1
    asyncio.run(run())


def test_recommendations_come_from_ratings_and_prices_only():
    rows = [{"id": f"m/{index}", "score": score, "cost": Decimal(cost), "leaving": leaving} for index, (score, cost, leaving) in enumerate(
        [(20, "0.001", False), (40, "0.009", False), (55, "0.05", False), (60, "0.5", False), (99, "0.01", True), (None, "0", False)])]
    assert [(row["id"], row["pick"]) for row in page.picks(rows)] == [("m/1", "cheap"), ("m/2", "middle"), ("m/3", "strong")]
    assert [row["id"] for row in page.picks(rows[:2])] == ["m/1"]
    assert page.picks(rows[5:]) == []
    row = lambda name, score, cost: {"id": name, "score": score, "cost": Decimal(cost), "leaving": False}
    offers = [row("a/weak", None, "0.001"), row("a/weak:free", None, "0"), row("b/good", None, "0.02"), row("b/good:free", None, "0"),
              row("c/lonely:free", None, "0")]
    assert [(item["id"], item["pick"]) for item in page.picks(offers)] == [("b/good:free", "free")]


def test_a_free_offer_nobody_serves_is_not_advised(tmp_path):
    price = {"prompt": "0.000001", "completion": "0.000002"}
    rows = [{"id": name, "pricing": price, "benchmarks": {"artificial_analysis": {"intelligence_index": score}}}
            for name, score in (("a/best", 60), ("a/next", 50))]
    rows += [{"id": row["id"] + ":free", "pricing": {"prompt": "0", "completion": "0"}} for row in rows]

    class Catalog:
        async def listing(self):
            return rows

        async def route(self, model):
            if model == "a/best:free":
                raise openrouter_route.Refused("no_route", model)

    async def run():
        setup = page.Setup(tmp_path / "home", tmp_path / "none")
        setup._catalogs["openrouter", False], setup.api_key = Catalog(), "key"
        return await setup.models(False)
    found = asyncio.run(run())
    assert [row["id"] for row in found["picks"] if row["pick"] == "free"] == ["a/next:free"]
    assert "a/best:free" not in [row["id"] for row in found["models"]]


# --- Moving from Hermes


@pytest.fixture
def hermes(tmp_path):
    root = tmp_path / ".hermes"

    def put(name, text):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    put("config.yaml", "timezone: Asia/Tokyo\n")
    put(".env", "KEY=OLD-SECRET\n")
    put("memories/USER.md", "Зовут Ана.\n")
    put("SOUL.md", "Отвечай коротко.\n")
    put("skills/.bundled_manifest", "arxiv:abc\n")
    put("skills/research/arxiv/SKILL.md", "stock")
    put("skills/casa/plantas/SKILL.md", "---\nname: plantas\n---\nRegar.\n")
    put("skills/casa/plantas/scripts/riego.py", "print(1)\n")
    put("skills/casa/plantas/.env", "OLD-SECRET")
    put("skills/casa/plantas/token.json", "OLD-SECRET")
    (root / "skills/casa/plantas/link").symlink_to(root / ".env")
    put("skills/aegia-role/SKILL.md", "x")
    job = lambda ident, prompt, schedule, **more: {"id": ident, "name": ident, "prompt": prompt, "schedule": schedule, **more}
    daily = {"kind": "cron", "expr": "0 9 * * *"}
    put("cron/jobs.json", json.dumps({"jobs": [
        job("итог", "Собери итог", daily, context_from=["сводка"], model="x/y", provider="z"),
        job("сводка", "Собери новости", daily, deliver="origin", skills=["plantas"]),
        job("riego", "Recuérdame regar", {"kind": "interval", "minutes": 90}, repeat={"times": 5, "completed": 2}, timezone="Europe/Madrid"),
        job("歯医者", "予約を思い出させて", {"kind": "once", "run_at": "2099-03-01T10:00:00+09:00"}),
        job("old", "x", {"kind": "once", "run_at": "2020-01-01T00:00:00+00:00"}),
        job("spent", "x", daily, repeat={"times": 1, "completed": 1}),
        job("code", "x", daily, script="x.py"), job("odd", "x", {"kind": "moon"}), "junk"]}))
    return root


def contents(root):
    return {path.relative_to(root): (path.read_bytes(), path.stat().st_mtime_ns) for path in root.rglob("*") if path.is_file()}


def test_what_is_the_owners_moves_and_the_rest_is_named(hermes, new_home):
    before = contents(hermes)
    found, = move.sources(hermes)
    assert found.memory == ["USER.md"] and found.manners == "Отвечай коротко." and list(found.skills) == ["plantas"]
    assert [job["id"] for job in found.jobs] == ["итог", "сводка", "riego", "歯医者"]
    assert {(kind, name, why) for kind, name, why in found.staying} == {
        ("skill", "aegia-role", "name"), ("job", "code", "script"), ("job", "odd", "unreadable")}
    homes.write(choice(), homes.Place(new_home, 8790))
    done, failed = move.bring(found, new_home, ["memory", "manners", "skills", "jobs"])
    assert done == {"memory": 1, "manners": 1, "skills": 1, "jobs": 4} and not failed
    assert contents(hermes) == before
    assert (new_home / "memories/USER.md").read_text() == "Зовут Ана.\n"
    soul = (new_home / "SOUL.md").read_text()
    assert "Эгида" in soul and soul.endswith("Отвечай коротко.\n")
    copied = {path.relative_to(new_home / "skills/casa/plantas").as_posix() for path in (new_home / "skills/casa/plantas").rglob("*") if path.is_file()}
    assert copied == {"SKILL.md", "scripts/riego.py"}
    assert not [path for path in new_home.rglob("*") if path.is_file() and "OLD-SECRET" in path.read_text(errors="ignore")]


def test_moved_jobs_wait_for_the_owner(hermes, new_home):
    found, = move.sources(hermes)
    move.bring(found, new_home, ["jobs"], "telegram")
    rows = {row["name"]: row for row in json.loads((new_home / "cron/jobs.json").read_text())["jobs"]}
    assert all(row["enabled"] is False and row["state"] == "paused" and row["deliver"] == "telegram" for row in rows.values())
    assert all(not row.get("model") and not row.get("provider") for row in rows.values())
    assert rows["сводка"]["timezone"] == "Asia/Tokyo" and rows["riego"]["timezone"] == "Europe/Madrid"
    assert rows["riego"]["repeat"]["times"] == 3 and rows["сводка"]["skills"] == ["plantas"]
    assert rows["итог"]["context_from"] == [rows["сводка"]["id"]]  # listed before the one it reads
    assert not (new_home / "memories/USER.md").exists() and not (new_home / "skills/home").exists()
    assert move.bring(found, new_home, ["jobs"])[0]["jobs"] == 0


def test_profiles_are_offered_and_an_empty_hermes_is_not(hermes, tmp_path):
    assert not any(move.sources(tmp_path / "none"))
    extra = hermes / "profiles" / "work" / "memories"
    extra.mkdir(parents=True)
    (extra / "MEMORY.md").write_text("w")
    (hermes / "profiles" / "empty").mkdir()
    assert [found.name for found in move.sources(hermes) if found] == ["", "work"]


# --- The first start and the one command


def test_the_first_start_leaves_the_greeting_to_the_installer(new_home):
    homes.write(choice(), homes.Place(new_home, 8790))
    marker = new_home / homes.FIRST_START
    assert marker.exists()
    # The gateway module reads the home's .env into its process, so it gets one of its own.
    done = subprocess.run([sys.executable, "-c", """
import asyncio, runpy, sys
handle = runpy.run_path(sys.argv[1])["handle"]
asyncio.run(handle("gateway:startup", {"platforms": ["telegram"]}))
""", str(ROOT / "hooks/aegia-online/handler.py")], capture_output=True, text=True, timeout=60, env=dict(os.environ, HERMES_HOME=str(new_home)))
    assert done.returncode == 0, done.stderr
    assert not marker.exists()


@pytest.mark.parametrize("lang, said", [("ru_RU.UTF-8", "уже установлена"), ("es_ES.UTF-8", "ya está instalada"), ("ja_JP.UTF-8", "already installed")])
def test_the_command_leaves_a_working_aegia_alone(tmp_path, lang, said):
    (tmp_path / ".aegia").mkdir()
    (tmp_path / ".aegia/config.yaml").write_text("model: mine\n")
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("systemctl", "curl", "uv"):
        (tools / name).write_text("#!/bin/sh\n[ \"$0\" = \"${0%curl}\" ] || exit 9\n")
        (tools / name).chmod(0o755)
    done = subprocess.run(["sh", str(ROOT / "scripts/install.sh")], capture_output=True, text=True, timeout=20,
                          env={"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "LANG": lang})
    assert done.returncode == 3 and said in done.stdout, done.stderr
    assert [path.name for path in (tmp_path / ".aegia").iterdir()] == ["config.yaml"]


def test_every_place_names_the_same_version_and_it_has_its_news():
    import tomllib

    import aegia_plugin

    number = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert number == aegia_plugin.__version__ == yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))["version"]
    assert set(yaml.safe_load((ROOT / "NEWS.yaml").read_text(encoding="utf-8"))[number]) == {"ru", "en", "es"}


def test_the_archive_holds_the_program_and_nothing_private(tmp_path):
    import tarfile

    subprocess.run(["bash", str(ROOT / "scripts/pack.sh"), str(tmp_path / "a.tar.gz")], check=True, capture_output=True, timeout=30)
    names = {name.removeprefix("aegia/") for name in tarfile.open(tmp_path / "a.tar.gz").getnames()}
    assert {"pyproject.toml", "requirements/hermes.toml", "install/bring.py", "install/aegia.ico", "install/page.html", "install/page.js",
            "install/words.yaml", "locales/en.yaml", "hooks/aegia-online/handler.py", "core/templates/SOUL.md"} <= names
    # A folder that merely lies here, like the pictures of a brand, never gets into the installer.
    assert {name.split("/")[0] for name in names if "/" in name} == {"chat", "core", "hooks", "install", "locales", "requirements"}
    assert not [name for name in names if "/" not in name and not name.endswith((".py", ".toml", ".yaml", "LICENSE", "README.md"))]


@pytest.mark.parametrize("arm, version, code, said", [("1", "14.6", 3, "уже установлена"), ("1", "26.0", 3, "уже установлена"),
                                                      ("1", "13.7", 1, "macOS 14"), ("", "15.1", 1, "процессором Apple")])
def test_the_command_knows_which_mac_will_do(tmp_path, arm, version, code, said):
    (tmp_path / ".aegia").mkdir()
    (tmp_path / ".aegia/config.yaml").write_text("model: mine\n")
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, answer in {"uname": "Darwin", "sysctl": arm, "sw_vers": version}.items():
        (tools / name).write_text(f"#!/bin/sh\necho '{answer}'\n")
        (tools / name).chmod(0o755)
    done = subprocess.run(["sh", str(ROOT / "scripts/install.sh")], capture_output=True, text=True, timeout=20,
                          env={"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "LANG": "ru_RU.UTF-8"})
    assert done.returncode == code and said in done.stdout + done.stderr


def test_an_older_home_learns_not_to_ask_twice_and_a_choice_made_there_stays(tmp_path):
    for before, after in (({"security": {"allow_lazy_installs": False}}, homes.ONE_QUESTION), ({}, homes.ONE_QUESTION), ({"security": None}, homes.ONE_QUESTION),
                          ({"security": {"approval": {"transport": "builtin"}}}, {"transport": "builtin"})):
        (tmp_path / "config.yaml").write_text(json.dumps(before | {"timezone": "Europe/Madrid"}))
        homes.catch_up(tmp_path)
        now = homes.read_config(tmp_path)
        assert now["security"]["approval"] == after and now["timezone"] == "Europe/Madrid"
        assert now["security"].get("allow_lazy_installs") == (before.get("security") or {}).get("allow_lazy_installs")
