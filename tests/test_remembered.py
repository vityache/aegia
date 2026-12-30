""""Do not ask about this again" is one exact step, given only by the owner, and never for what cannot be undone."""

import json
import threading
from types import SimpleNamespace

import pytest

from aegia_plugin.core import decisions, owner_button, remembered, self_tool, tool_gate
from aegia_plugin.core.reviewer import gate, runtime
from test_decisions import owner, reviewer  # noqa: F401
from test_pictures import configure
from test_stand import stand

HARMLESS = {"verdict": "reject", "reason": "Об этом не просили", "principles": ["П15"]}


@pytest.fixture
def desk(owner, reviewer, monkeypatch, tmp_path):  # noqa: F811
    (tmp_path / "config.yaml").write_text(json.dumps({"plugins": {"entries": {"aegia": {"settings": {"pilot": {"remember_decisions": True}}}}}}))
    owner.access.ingress.forwarded = False
    owner.buttons, owner.reviewer, count = [], reviewer, iter(range(1000))
    reviewer.reply = HARMLESS

    def confirm(_ingress, _session, _chat, text, _yes, _no, always=""):
        owner.cards.append(text)
        owner.buttons.append(always)
        return owner.answer
    monkeypatch.setattr(owner_button, "confirm", confirm)

    def ask(command, answer=True, **more):
        """A new request of the owner each time: what was refused before does not stand in the way."""
        owner.access.completed.clear()
        owner.answer = answer
        seen = len(owner.cards)
        result = owner.call(command, tool_call_id=f"c{next(count)}", **more)
        return result is None, len(owner.cards) - seen
    owner.ask = ask
    return owner


def test_the_third_button_comes_with_the_second_yes_and_ends_the_questions(desk):
    assert desk.ask("python3 merge.py") == (True, 1) and desk.buttons == [""]
    assert desk.ask("python3 merge.py", owner_button.ALWAYS) == (True, 1) and desk.buttons[1].startswith("stop_always")
    assert desk.ask("python3 merge.py", False) == (True, 0)
    # Another command, and the same one in another folder, are other steps.
    assert desk.ask("python3 merge.py --all", False) == (False, 1)
    assert not remembered.allowed(remembered.step_key("terminal", {"command": "python3 merge.py"}, "/elsewhere", (), ("x", ("П15. y",))))


def test_a_no_starts_the_count_anew_and_silence_counts_as_nothing(desk):
    for answer in (True, False, True):
        desk.ask("python3 merge.py", answer)
    assert desk.buttons == ["", "stop_always ", ""]
    desk.ask("python3 merge.py", None)
    desk.ask("python3 merge.py")
    assert desk.buttons[-1]


def test_a_changed_script_is_asked_about_again(desk, tmp_path):
    script = tmp_path / "work.py"
    script.write_text("print(1)\n")
    command = f"python3 {script}"
    desk.ask(command)
    desk.ask(command, owner_button.ALWAYS)
    assert desk.ask(command) == (True, 0)
    script.write_text("print(2)\n")
    assert desk.ask(command, False) == (False, 1)


@pytest.mark.parametrize("command,reply", [
    ("rm -r /srv/old", HARMLESS), ("systemctl restart nginx", HARMLESS), ("pip install x", HARMLESS),
    ("git push origin main", HARMLESS), ("python3 merge.py", HARMLESS | {"principles": ["П1", "П15"]}),
    ("python3 merge.py", HARMLESS | {"principles": ["П4"]}), ("python3 merge.py", "maybe"),
    ("TOKEN=" + "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789 python3 merge.py", HARMLESS)])
def test_what_cannot_be_undone_is_asked_about_every_time(desk, command, reply):
    desk.reviewer.reply = reply
    for _ in range(4):
        assert desk.ask(command) == (True, 1)
    assert not any(desk.buttons) and not remembered.rules()


def test_an_old_consent_does_not_cover_a_new_danger(desk):
    desk.ask("python3 merge.py")
    desk.ask("python3 merge.py", owner_button.ALWAYS)
    desk.reviewer.reply = HARMLESS | {"principles": ["П2"]}
    assert desk.ask("python3 merge.py", False) == (False, 1)


def test_a_rule_works_only_for_the_owners_own_words(desk):
    desk.ask("python3 merge.py")
    desk.ask("python3 merge.py", owner_button.ALWAYS)
    desk.access.ingress.forwarded = True
    assert desk.ask("python3 merge.py", False) == (False, 1) and not desk.buttons[-1]
    desk.access.ingress.forwarded = False
    desk.live = False  # a scheduled job or a subagent
    assert desk.ask("python3 merge.py") == (False, 0)


def test_a_refusal_in_the_same_request_stands(desk):
    desk.ask("python3 merge.py")
    desk.ask("python3 merge.py", owner_button.ALWAYS)
    desk.access.completed["stop"] = decisions.REFUSED
    assert desk.call("python3 merge.py", tool_call_id="late")["action"] == "block"


def test_the_role_learns_too_and_only_this_role(desk):
    desk.reviewer.reply = {"verdict": "approve", "reason": "ok", "principles": []}
    desk.outside = "files"
    assert desk.ask("ls") == (True, 1)
    assert desk.ask("ls", owner_button.ALWAYS) == (True, 1) and desk.buttons[-1].startswith("role_outside_always")
    assert desk.ask("ls", False) == (True, 0) and desk.access.completed["role", "files"] is True
    desk.outside = "web"
    assert desk.ask("ls", False)[1] == 1
    assert remembered.group_key("Риелтор", "files") != remembered.group_key("Юрист", "files")


def test_the_owner_sees_the_list_and_takes_a_rule_back(desk, monkeypatch):
    for command in ("python3 one.py", "python3 two.py"):
        desk.ask(command)
        desk.ask(command, owner_button.ALWAYS)
    tool = self_tool.SelfTool(SimpleNamespace(current=lambda: (desk.access, (), {})))
    listed = json.loads(tool.handle({"operation": "allowed"}))["steps"]
    assert [row["number"] for row in listed] == [1, 2] and "python3 one.py" in listed[0]["step"]
    assert "- python3 one.py" in remembered.session_note({"platform": "telegram"}) and not remembered.session_note({"platform": "cron"})
    assert "one.py" in self_tool.said("ask 1") and desk.ask("python3 one.py", False) == (False, 1)
    assert desk.ask("python3 two.py") == (True, 0)
    assert self_tool.said("ask 7") and self_tool.said("ask x") is None and self_tool.said("route x") is None
    assert json.loads(tool.handle({"operation": "ask_again"}))["status"] == "invalid"
    assert json.loads(tool.handle({"operation": "ask_again", "number": 0}))["status"] == "removed"
    assert desk.ask("python3 two.py", False) == (False, 1) and not remembered.report()


def test_switched_off_or_broken_it_only_asks_more(desk, tmp_path):
    desk.ask("python3 merge.py")
    desk.ask("python3 merge.py", owner_button.ALWAYS)
    path = tmp_path / "plugin-data/aegia/allowed.json"
    kept = path.read_text()
    path.write_text("{")
    assert desk.ask("python3 merge.py") == (True, 1)
    path.write_text(kept)
    (tmp_path / "config.yaml").write_text("{}")
    assert desk.ask("python3 merge.py") == (True, 1) and not desk.buttons[-1]


def test_the_model_cannot_write_the_list_itself(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    path = tmp_path / "plugin-data/aegia/allowed.json"
    path.parent.mkdir(parents=True)
    for tool, args in (("terminal", {"command": f"echo '{{}}' > {path}"}), ("write_file", {"path": str(path), "content": "{}"}),
                       ("execute_code", {"code": f"open('{path}', 'w').write('x')"})):
        found = tool_gate.findings_for(tool, args)
        assert "правка разрешений владельца" in {finding.rule for finding in found} and tool_gate.never_asked(found), tool
    assert not tool_gate.findings_for("terminal", {"command": f"cat {path}"})
    assert gate.findings_for_tool("write_file", {"path": str(tmp_path / "notes.json"), "content": "{}"}) == ()


def test_the_three_buttons_are_told_apart(monkeypatch):
    """The real card: once, from now on, no; a typed "yes" is once."""
    from approval import clarify_gateway

    class Adapter:
        async def send_clarify(self, choices, **_):
            self.choices = choices
            return SimpleNamespace(success=True)
    import asyncio
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    adapter = Adapter()
    for answer, expected in (("Раз", True), ("Всегда", owner_button.ALWAYS), ("Нет", False), ("sí", True), ("всегда да", False), (None, None)):
        monkeypatch.setattr(clarify_gateway, "wait_for_response", lambda *_a, answer=answer: answer)
        result = owner_button.confirm(SimpleNamespace(adapter=adapter, loop=loop), "s", "1", "?", "Раз", "Нет", "Всегда")
        assert (result if expected is not False else bool(result)) == expected, answer
        assert adapter.choices == ["Раз", "Всегда", "Нет"]
    for given, choices in ((("", "Покажи"), ["Раз", "Покажи", "Нет"]), (("Всегда", "Покажи"), ["Раз", "Всегда", "Покажи", "Нет"]), (("", "Раз"), ["Раз", "Нет"])):
        monkeypatch.setattr(clarify_gateway, "wait_for_response", lambda *_a, choices=choices: choices[-2])
        result = owner_button.confirm(SimpleNamespace(adapter=adapter, loop=loop), "s", "1", "?", "Раз", "Нет", *given)
        assert adapter.choices == choices and result == (owner_button.SHOW if "Покажи" in choices else True)
    loop.call_soon_threadsafe(loop.stop)


def test_the_owner_stops_the_questions_through_telegram(tmp_path):
    def setup(home, env):
        configure(home, env)
        path = home / "config.yaml"
        config = json.loads(path.read_text())
        pilot = config["plugins"]["entries"]["aegia"]["settings"]["pilot"]
        pilot.update(owner_decides=True, remember_decisions=True, roles=True)
        config["approvals"] = {"mode": "off"}
        path.write_text(json.dumps(config))
        role = home / "role"
        role.mkdir()
        (role / "manifest.yaml").write_text(json.dumps({"role": {
            "name": "Archivist", "summary": "x", "skills": [], "tools": ["web"], "principles": ["x"], "sources": [], "checks": [], "missing": []}}))

    def exercise(home, gateway):
        for label, cards in (("1", 1), ("2", 1), ("1", 0)):
            since = stand.call(stand.PORT, "/ctl/state")["seq"]
            stand.call(stand.PORT, "/ctl/model-choices", [
                {"name": "terminal", "args": {"command": "echo hello"}}, {"text": "Стенд закончил ход."}])
            stand.call(stand.PORT, "/ctl/message", {"text": "Say hello"})
            if cards:
                from test_pictures import press
                press(since, label, gateway)
            stand.wait_reply(stand.PORT, since, 60, gateway, "Стенд закончил ход")
            stand.wait_idle(home, 40, gateway)
            events = stand.call(stand.PORT, f"/ctl/events?since={since}")
            assert len([e for e in events if e["dir"] == "out" and e.get("buttons")]) == cards
        assert [row["what"] for row in json.loads((home / "plugin-data/aegia/allowed.json").read_text())["rules"]]
        since = stand.call(stand.PORT, "/ctl/state")["seq"]
        stand.call(stand.PORT, "/ctl/message", {"text": "/aegia ask 1"})
        assert "Archivist" in stand.wait_reply(stand.PORT, since, 40, gateway, "Снова буду спрашивать")

    stand.run(tmp_path / "run", messages=[], configure=setup, exercise=exercise)
