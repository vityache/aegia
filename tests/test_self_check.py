"""Aegia notices what has stopped working, tells it once, and does not cry wolf."""

import json
import threading
from types import SimpleNamespace

from agent.i18n import reset_language_cache
import pytest

from aegia_plugin.core import capabilities, channels, connections, delivery, libraries, self_check, self_tool
from aegia_plugin.core.self_check import Look
from test_stand import stand


@pytest.fixture
def world(_isolated_home, monkeypatch):
    """What the looks answer, what the owner has heard, and the clock."""
    state = SimpleNamespace(looks=[Look("model"), Look("program", "tool")], answered={"model", "programs", "internet"},
                            heard=[], heavy=[], now=1_000_000.0, night=False, reached=True)

    def around(heavy=True, deep=False, suspects=()):
        state.heavy.append(heavy)
        return list(state.looks), set(state.answered)
    monkeypatch.setattr(self_check, "look_around", around)
    monkeypatch.setattr(self_check, "tell", lambda text: state.reached and state.heard.append(text) is None)
    monkeypatch.setattr(self_check, "night", lambda: state.night)
    self_check._failures.clear()
    self_check._noted.clear()

    def step(*looks):
        if looks:
            state.looks = list(looks)
        state.now += 600
        return self_check.step(clock=lambda: state.now)
    state.step = step
    return state


def test_a_blink_is_not_news_and_a_breakage_is_told_once(world):
    assert world.step() == self_check.USUAL
    broken = Look("model", trouble="model", detail="Баланс кончился.")
    assert world.step(broken) == self_check.AGAIN and not world.heard
    world.step(Look("model"))
    world.step(broken)
    assert not world.heard
    assert world.step(broken) == self_check.USUAL and len(world.heard) == 1
    assert "Модель." in world.heard[0] and "Баланс кончился." in world.heard[0] and "/model" in world.heard[0]
    world.step(broken)
    assert len(world.heard) == 1
    world.step(Look("model"))
    assert "Снова работает: модель" in world.heard[1]
    world.step(Look("model"))
    assert len(world.heard) == 2


def test_what_never_worked_here_is_not_a_breakage(world):
    gone = Look("program", "never", "program")
    for _ in range(3):
        world.step(gone)
    assert not world.heard
    world.step(Look("program", "never"))
    world.step(gone)
    world.step(gone)
    assert "never" in world.heard[0]


def test_at_night_and_without_a_channel_the_news_waits(world):
    broken = Look("schedule", trouble="schedule")
    world.night = True
    for _ in range(3):
        assert world.step(broken) == self_check.AGAIN
    world.night, world.reached = False, False
    assert world.step(broken) == self_check.AGAIN and not world.heard
    world.reached = True
    world.step(broken)
    assert len(world.heard) == 1
    # Its end, too, is not lost when nobody could be told.
    world.reached = False
    world.step(Look("schedule"))
    world.reached = True
    world.step(Look("schedule"))
    assert "Снова работает: расписание" in world.heard[1]


def test_what_the_owner_took_away_is_forgotten_and_a_silent_look_changes_nothing(world):
    world.answered = {"services"}
    world.step(Look("service", "notes"))
    for _ in range(2):
        world.step(Look("service", "notes", "service"))
    assert len(world.heard) == 1
    world.answered = set()  # no network: the look was not made
    world.looks = []
    world.step()
    assert self_check.known_troubles()
    world.answered = {"services"}
    world.step()
    assert not self_check.known_troubles() and len(world.heard) == 1
    world.step(Look("program", "mine"))
    self_check.forget("program:mine")
    for _ in range(3):
        world.step(Look("program", "mine", "program"))
    assert len(world.heard) == 1


def test_heavy_looks_are_rare(world):
    for _ in range(40):  # 600 seconds each
        world.step()
    assert world.heavy.count(True) == 2


def test_the_model_learns_of_a_trouble_once_in_a_conversation(world):
    assert self_check.note("s") == ""
    broken = Look("service", "notes", "sign_in")
    world.step(Look("service", "notes"))
    world.step(broken)
    world.step(broken)
    assert "войди в notes заново" in self_check.note("s") and self_check.note("s") == ""
    assert "notes" in self_check.note("other") and self_check.note("") == ""
    world.step(Look("service", "notes"))
    assert "прошли" in self_check.note("s") and self_check.note("s") == ""
    assert self_check.note("new") == ""


def test_the_owner_asks_and_hears_everything_without_a_second_notice(world):
    broken = Look("search", trouble="search")
    world.looks = [Look("model"), broken, Look("program", "never", "program")]
    said = self_tool.said("")
    assert said.index("Поиск в интернете") < said.index("Работает: модель") and "never" not in said
    world.step(broken)
    world.step(broken)
    assert not world.heard
    world.looks = [Look("model")]
    assert "поломок нет" in self_check.check()


def test_the_command_tells_only_the_owner(world, _isolated_home):
    from aegia_plugin import commands

    configured(_isolated_home, plugins={"entries": {"aegia": {"settings": {"pilot": {"owners": [1]}}}}})
    source = lambda **more: SimpleNamespace(**{"platform": SimpleNamespace(value="telegram"), "chat_type": "dm", "user_id": "1"} | more)  # noqa: E731
    assert "поломок нет" in commands.run("", source=source())
    for other in (source(user_id="2"), source(chat_type="group"), source(platform=SimpleNamespace(value="discord"))):
        assert commands.run("", source=other) == commands.USAGE == commands.run("ask 0", source=other)


def test_every_trouble_can_be_said(monkeypatch):
    assert {look for look in self_check.TROUBLES} - set(self_check.WHAT) == {"door", "sign_in"}
    for lang, letters in (("ru", True), ("en", False)):
        monkeypatch.setenv("HERMES_LANGUAGE", lang)
        reset_language_cache()
        for trouble in self_check.TROUBLES:
            kind = {"door": "model", "sign_in": "service"}.get(trouble, trouble)
            line = Look(kind, "x", trouble).line()
            assert "{" not in line and line[0].isupper()
    monkeypatch.undo()
    reset_language_cache()


# --- the looks themselves ----------------------------------------------------


def configured(home, **more):
    (home / "config.yaml").write_text(json.dumps(more))


def test_without_the_network_only_the_network_is_blamed(_isolated_home, monkeypatch):
    configured(_isolated_home, mcp_servers={"notes": {"url": "https://a.example", "aegia": {"reads": []}}})
    monkeypatch.setattr(self_check, "online", lambda: False)
    monkeypatch.setattr(connections, "look", lambda _target: 1 / 0)
    looks, answered = self_check.look_around()
    assert [look.kind for look in looks if look.trouble] == ["internet"] and "services" not in answered


def test_a_healthy_empty_home_has_no_troubles(_isolated_home, monkeypatch):
    monkeypatch.setattr(self_check, "online", lambda: True)
    looks, _answered = self_check.look_around()
    assert not [look for look in looks if look.trouble] and Look("guard") in looks


def test_the_guard_is_tried_on_a_real_danger(monkeypatch):
    from aegia_plugin.core import tool_gate

    monkeypatch.setattr(tool_gate, "findings_for", lambda *_: ())
    assert self_check._guard(False)[0].trouble == "guard"


def test_broken_settings_are_named(_isolated_home):
    (_isolated_home / "limits.yaml").write_text("limits: [\n")
    assert [look.name for look in self_check._settings(False) if look.trouble] == ["limits.yaml"]


def test_services_tell_a_lost_sign_in_from_silence(_isolated_home, monkeypatch):
    configured(_isolated_home, mcp_servers={name: {"url": f"https://{name}.example", "aegia": {"reads": []}} for name in ("ok", "out", "down")})

    def look(target):
        if target.name == "out":
            raise connections.SignIn
        return 1 / (target.name == "ok")
    monkeypatch.setattr(connections, "look", look)
    assert {look.name: look.trouble for look in self_check._services(False)} == {"ok": "", "out": "sign_in", "down": "service"}


def test_a_library_and_a_missing_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(libraries, "wanted", lambda: ("a", "b"))
    monkeypatch.setattr(libraries, "python", lambda: tmp_path / "python")
    assert all(look.trouble for look in self_check._libraries(False))
    (tmp_path / "python").touch()
    monkeypatch.setattr(libraries, "probe", lambda name: (["a"], "") if name == "a" else ([], "ImportError"))
    assert [look.trouble for look in self_check._libraries(False)] == ["", "library"]


def test_the_model_door_and_its_refusal(_isolated_home, monkeypatch):
    configured(_isolated_home, model={"base_url": "http://127.0.0.1:1/llm/v1"},
               plugins={"entries": {"aegia": {"settings": {"pilot": {"cloud_pictures": True}}}}})
    assert self_check._model(False) == [Look("model", trouble="door")]
    monkeypatch.setattr(self_check, "_json", lambda url, _s=20: (503, {}) if url.endswith("paid") else (200, {"refusal": "Денег нет."}))
    assert self_check._model(False)[0].line().count("Денег нет.") == 1
    monkeypatch.setattr(self_check, "_json", lambda url, _s=20: (200, {"ready": True, "pictures": False}))
    assert [look.trouble for look in self_check._model(False)] == ["", "pictures"]
    configured(_isolated_home, model={"base_url": "https://elsewhere.example/v1"})
    assert self_check._model(False) == []


def test_search_is_tried_only_after_real_failures(monkeypatch):
    from tools import web_tools

    asked = []
    good = json.dumps({"success": True, "data": {"web": [{"url": "x"}]}})
    monkeypatch.setattr(channels, "toolsets", lambda: ["web"])
    monkeypatch.setattr(web_tools, "web_search_tool", lambda *a, **k: asked.append(a) or good)
    self_check._failures.clear()
    fail = lambda: self_check.post_tool_call(tool_name="web_search", result='{"success": false, "error": "x"}')  # noqa: E731
    fail()
    fail()
    self_check.post_tool_call(tool_name="web_search", result=good)
    fail()
    assert self_check._web(False) == [] and not asked
    fail()
    fail()
    assert self_check._web(False) == [Look("search")] and len(asked) == 1 and not self_check._failures
    self_check.post_tool_call(tool_name="terminal", result="whatever", status="error")
    self_check.post_tool_call(tool_name="web_search", result=None, status="cancelled")
    assert not self_check._failures


def test_one_dead_page_among_good_ones_is_not_a_failure():
    self_check._failures.clear()
    rows = [{"url": "a", "error": "404"}, {"url": "b", "content": "text"}]
    self_check.post_tool_call(tool_name="web_extract", result=json.dumps({"results": rows}))
    assert not self_check._failures
    self_check.post_tool_call(tool_name="web_extract", result=json.dumps({"results": rows[:1]}))
    assert self_check._failures == {"web_extract": 1}


def test_a_silent_schedule_and_a_lost_channel(_isolated_home, monkeypatch):
    from cron import jobs
    from gateway import status

    configured(_isolated_home, platforms={"telegram": {"enabled": True}, channels.CHAT: {"enabled": True}})
    monkeypatch.setattr(self_check, "_gateway", lambda: (None, None))
    monkeypatch.setattr(jobs, "list_jobs", lambda: [{"id": "1"}])
    monkeypatch.setattr(jobs, "get_ticker_success_age", lambda: 5000.0)
    assert self_check._schedule(False)[0].trouble == "schedule"
    monkeypatch.setattr(jobs, "get_ticker_success_age", lambda: 30.0)
    assert not self_check._schedule(False)[0].trouble
    monkeypatch.setattr(status, "read_runtime_status", lambda: {"platforms": {"telegram": {"state": "retrying"}, channels.CHAT: {"state": "connected"}}})
    assert [(look.name, look.trouble) for look in self_check._channels(False)] == [("Telegram", "channel"), ("в браузере", "")]


def test_hermes_still_has_the_way_to_the_owner():
    from gateway.run import GatewayRunner

    assert callable(GatewayRunner._home_channel_transports) and callable(GatewayRunner._send_home_channel_message)


# --- mending -----------------------------------------------------------------


def test_an_expired_sign_in_is_renewed_and_a_silent_service_is_left_alone(_isolated_home, monkeypatch):
    configured(_isolated_home, mcp_servers={"notes": {"url": "https://a.example", "aegia": {"reads": ["find"]}}})
    access = SimpleNamespace(ingress=None, completed={}, asking=threading.Lock())
    tools = SimpleNamespace(current=lambda: (access, ("1", "1", "5"), {}), say=lambda name, **_: {"reply": name})
    saved = []
    ask = lambda: delivery.Delivery(tools).run({"operation": "install", "kind": "connection", "name": "notes"})  # noqa: E731
    monkeypatch.setattr(connections, "save", lambda target, reads, auth=False: saved.append((target, reads, auth)) or "")
    monkeypatch.setattr(connections, "remove", lambda _name: 1 / 0)
    monkeypatch.setattr(connections, "look", lambda _target: None)
    assert ask()["status"] == "already_installed"
    monkeypatch.setattr(connections, "look", lambda _target: 1 / 0)
    assert ask()["status"] == "failed" and not saved

    def closed(_target):
        raise connections.SignIn
    monkeypatch.setattr(connections, "look", closed)
    monkeypatch.setattr(connections, "sign_in", lambda _target, _tell: "вход не завершён")
    assert ask()["status"] == "failed" and not saved
    monkeypatch.setattr(connections, "sign_in", lambda _target, _tell: "")
    assert ask()["status"] == "installed"
    assert saved == [(connections.Service("notes", "https://a.example"), ["find"], True)]


def test_a_real_gateway_tells_the_owner_and_the_command_answers(tmp_path):
    """The whole way: a program the skill needs disappears, the gateway says it by itself, /aegia shows it."""
    tool = tmp_path / "bin" / "fixturetool"

    def configure(home, env):
        env["AEGIA_STAND_AGENT_TOOLS"] = "1"
        env["TELEGRAM_HOME_CHANNEL"] = str(stand.OWNER)
        path = home / "skills/group/one/SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("---\nname: one\ndescription: Fixture.\nprerequisites:\n  commands: [fixturetool]\n---\n# one\n")
        tool.parent.mkdir()
        tool.write_text("#!/bin/sh\n")
        tool.chmod(0o755)
        env["PATH"] = f"{env['PATH']}:{tool.parent}"
        # Real pauses are minutes and hours, and nights are nights.
        (home / "sitecustomize.py").write_text(
            "import sys, importlib.abc\n"
            "class Quick(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, name, path, target=None):\n"
            "        if name != 'aegia_plugin.core.self_check': return None\n"
            "        sys.meta_path.remove(self)\n"
            "        import importlib.util\n"
            "        spec = importlib.util.find_spec(name)\n"
            "        run = spec.loader.exec_module\n"
            "        def load(module):\n"
            "            run(module)\n"
            "            module.FIRST = module.AGAIN = module.USUAL = 1\n"
            "            module.night = lambda: False\n"
            "            module.online = lambda: True\n"
            "        spec.loader.exec_module = load\n"
            "        return spec\n"
            "sys.meta_path.insert(0, Quick())\n")
        env["PYTHONPATH"] = str(home)
        config = home / "config.yaml"
        profile = json.loads(config.read_text())
        profile["plugins"]["entries"] = {"aegia": {"settings": {"pilot": {"owners": [stand.OWNER], "agent_tools": True, "self_check": True}}}}
        config.write_text(json.dumps(profile))

    def exercise(home, gateway):
        state = home / "plugin-data/aegia/self-check.json"

        def until(ready):
            for _ in range(150):
                if ready():
                    return
                threading.Event().wait(0.2)
            raise AssertionError(state.read_text() if state.exists() else "the rounds never ran")
        until(lambda: state.exists() and "program:fixturetool" in state.read_text())
        since = stand.call(stand.PORT, "/ctl/state")["seq"]
        tool.rename(tool.with_name("elsewhere"))
        said = stand.wait_reply(stand.PORT, since, 40, gateway, "fixturetool")
        assert "Проверила себя" in said and "поставь fixturetool" in said
        since = stand.call(stand.PORT, "/ctl/state")["seq"]
        stand.call(stand.PORT, "/ctl/message", {"text": "/aegia"})
        assert "Программа fixturetool" in stand.wait_reply(stand.PORT, since, 40, gateway, "Не работает")
        since = stand.call(stand.PORT, "/ctl/state")["seq"]
        tool.with_name("elsewhere").rename(tool)
        assert "fixturetool" in stand.wait_reply(stand.PORT, since, 40, gateway, "Снова работает")
        assert not [e for e in stand.call(stand.PORT, "/ctl/events?since=0") if e["dir"] == "model_evidence"]

    stand.run(tmp_path / "home", messages=[], configure=configure, exercise=exercise)
