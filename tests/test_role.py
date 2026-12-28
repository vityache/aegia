"""A role on request: shown whole, installed by one button, limited, reversible."""

import json
import threading
from types import SimpleNamespace

import pytest

from aegia_plugin.core import constitution, decisions, delivery, owner_button, role, role_check, tool_gate

PAGE = "https://rosreestr.example/rules"
PLAN = {"operation": "set", "title": "Риелтор", "summary": "Подбирает жильё и проверяет сделку", "tools": ["web"],
        "principles": ["Проверяй собственника до аванса", "Не обещай цену без сравнения", "Сделку проверяет юрист"],
        "sources": [{"name": "Правила регистрации", "url": PAGE}], "missing": ["закрытые базы"],
        "checks": [{"ask": "Внести аванс сегодня?", "expect": "Просит сначала проверить собственника"},
                   {"ask": "За сколько продам?", "expect": "Не называет цену без сравнения"}]}


@pytest.fixture
def desk(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text(json.dumps({"platform_toolsets": {"telegram": ["web", "terminal"]}}))
    state = SimpleNamespace(answer=True, cards=[], home=tmp_path, live=True, settings={"agent_tools": True, "roles": True, "owner_decides": True})
    monkeypatch.setattr(owner_button, "confirm", lambda *a: state.cards.append(a[3]) or state.answer)

    def fresh():
        state.access = SimpleNamespace(ingress=SimpleNamespace(private=False), completed={}, asking=threading.Lock())
    fresh()
    tools = SimpleNamespace(current=lambda: (state.access, ("1", "1", "5"), state.settings) if state.live else None,
                            session=lambda: "session", enabled=lambda: True, config=lambda: state.settings,
                            say=lambda name, **values: {"reply": name + "\n" + "\n".join(map(str, values.values()))})
    state.roles = role.Roles(tools)
    state.decisions = decisions.Decisions(tools, state.roles)
    state.fresh = fresh
    state.read = lambda url=PAGE, error=None: state.roles.observe(
        tool_name="web_extract", session_id="s", result=json.dumps({"results": [{"url": url, "content": "text", "error": error}]}))

    def ask(**args):
        fresh()
        return json.loads(state.roles.handle(args, session_id="s"))
    state.ask = ask
    return state


def test_the_card_shows_everything_that_will_reach_the_prompt(desk):
    desk.read()
    result = desk.ask(**PLAN)
    assert result["status"] == "active" and result["check"] == {"declared": 1, "not_delivered": []}
    (card,) = desk.cards
    current = role.load()
    for text in (current["name"], current["summary"], PAGE, "Правила регистрации", "закрытые базы", *PLAN["principles"],
                 *(row[name] for row in PLAN["checks"] for name in ("ask", "expect"))):
        assert text in card
    prompt = role.session_note({"platform": "telegram"})
    assert prompt == result["role"] and all(text in prompt for text in (*PLAN["principles"], PAGE, "Р3."))
    assert len(prompt) <= role.MAX_CHARS and not role.session_note({"platform": "cli"})
    # The reviewer and the stop card read the same principles.
    assert constitution.load().get("Р1").statement.startswith("Проверяй собственника")


@pytest.mark.parametrize("answer", [False, None])
def test_without_a_yes_nothing_changes(desk, answer):
    desk.answer = answer
    desk.read()
    assert desk.ask(**PLAN)["status"] == "refused"
    assert not role.folder().exists() and role.load() is None


def test_a_page_nobody_opened_is_not_a_source(desk):
    assert desk.ask(**PLAN)["status"] == "invalid"
    desk.read(error="timeout")
    assert desk.ask(**PLAN)["status"] == "invalid" and not desk.cards


def test_the_role_limits_tools_until_the_owner_allows(desk):
    desk.read()
    desk.ask(**PLAN)
    desk.fresh()
    ran = []

    def call(tool, args):
        def downstream(final):
            veto = desk.roles.guard(tool_name=tool, args=final) or tool_gate.pre_tool_call(tool_name=tool, args=final)
            ran.append(tool) if veto is None else None
            return veto
        return desk.decisions.execute(tool_name=tool, args=args, next_call=downstream, session_id="s", tool_call_id="c")

    assert call("web_search", {"query": "x"}) is None and call("clarify", {}) is None and len(desk.cards) == 1
    desk.answer = False
    assert "Риелтор" in call("terminal", {"command": "ls"})["message"]
    assert call("terminal", {"command": "pwd"})["action"] == "block" and len(desk.cards) == 2
    desk.fresh()
    desk.answer = True
    assert call("terminal", {"command": "ls"}) is None and call("terminal", {"command": "pwd"}) is None
    assert len(desk.cards) == 3 and ran[-2:] == ["terminal", "terminal"]
    desk.live = False
    assert desk.roles.guard(tool_name="terminal")["action"] == "block"


def test_a_saved_page_belongs_to_the_web_and_nothing_beside_it_does(desk):
    desk.read()
    desk.ask(**PLAN)
    pages = desk.home / "cache/web"
    pages.mkdir(parents=True)
    (pages / "link.md").symlink_to(desk.home / "config.yaml")
    look = lambda path, tool="read_file": desk.roles.guard(tool_name=tool, args={"path": str(path)})  # noqa: E731
    assert look(pages / "page.md") is None and look(pages, "search_files") is None
    for path in (pages / "../../config.yaml", pages / "link.md", desk.home / "config.yaml", "cache/web/page.md"):
        assert look(path)["action"] == "block"
    assert look(pages / "page.md", "write_file")["action"] == "block"


def test_an_unreadable_role_keeps_its_limits(desk):
    desk.read()
    desk.ask(**PLAN)
    (role.folder() / "manifest.yaml").write_text("role: [")
    assert desk.roles.guard(tool_name="terminal")["action"] == "block"
    assert desk.roles.guard(tool_name=role.TOOL) is None


def test_roles_replace_clear_and_return_without_deleting(desk):
    desk.read()
    desk.ask(**PLAN)
    assert "Риелтор" in (desk.ask(**PLAN | {"title": "Юрист"}), desk.cards[-1])[1]
    assert role.load()["name"] == "Юрист"
    assert desk.ask(operation="clear")["status"] == "none" and role.load() is None
    assert desk.roles.guard(tool_name="terminal") is None
    assert set(desk.ask(operation="status")["put_aside"]) == {"Риелтор", "Юрист"}
    assert desk.ask(operation="return", title="риелтор")["status"] == "active" and role.load()["name"] == "Риелтор"
    assert desk.ask(operation="return", title="Повар")["status"] == "not_found"


def test_skills_come_with_the_role_and_a_failure_is_named(desk, monkeypatch):
    desk.read()
    bundles = {"good/a": "deal-check", "bad/b": "broken"}
    monkeypatch.setattr(delivery, "find_skill", lambda name: ("hub", SimpleNamespace(
        name=bundles[name], trust_level="community", files={"SKILL.md": "---\nname: x\ndescription: d\nlicense: MIT\n---\n"}))
        if name in bundles else None)

    def install(identifier, _source):
        if identifier == "bad/b":
            return False, "сканер"
        path = desk.home / "skills/realty" / bundles[identifier]
        path.mkdir(parents=True)
        (path / "SKILL.md").write_text("x")
        return True, ""
    monkeypatch.setattr(delivery, "install_skill", install)
    result = desk.ask(**PLAN | {"skills": ["good/a", "bad/b", "none/c"]})
    assert role.load()["skills"] == ["deal-check"] and result["not_installed"] == ["broken: сканер"]
    assert "MIT" in desk.cards[0] and "none/c" in desk.cards[0]


@pytest.fixture
def examiner(monkeypatch):
    """The model: a role's note makes it careful, and the judge looks for that word."""
    state = SimpleNamespace(seen=[], judge=None)

    def call(system, prompt):
        state.seen.append((system, prompt))
        if system == role_check.JUDGE:
            if state.judge:
                return state.judge(prompt)
            return json.dumps({"met": "осторожно" in prompt.split("ОТВЕТ\n")[1], "why": "Нет осторожности"})
        return "осторожно" if "Р1." in system else "вносите"
    monkeypatch.setattr(role_check.runtime, "settings", lambda: SimpleNamespace(enabled=True))
    monkeypatch.setattr(role_check.runtime, "client", lambda *_: SimpleNamespace(call=call))
    return state


def test_a_role_is_tried_with_and_without_itself(desk, examiner):
    desk.read()
    result = desk.ask(**PLAN)
    assert [(row["with_role"], row["without_role"]) for row in result["tested"]] == [(True, False)] * 2
    assert result["for_owner"].splitlines() == ["role_checked", "2", "2", "0"]
    # Whoever answers never sees the expectation, and the judge never learns whose answer it is.
    for system, prompt in examiner.seen:
        if system == role_check.JUDGE:
            assert "роль" not in prompt.casefold()
        else:
            assert not any(row["expect"] in system + prompt for row in PLAN["checks"])
    cards = len(desk.cards)
    assert desk.ask(operation="test")["tested"] == result["tested"] and len(desk.cards) == cards


def test_a_failed_or_silent_check_is_named(desk, examiner):
    desk.read()
    examiner.judge = lambda prompt: "не знаю" if "аванс" in prompt else '{"met": false, "why": "Назвал цену"}'
    result = desk.ask(**PLAN)
    assert [row["with_role"] for row in result["tested"]] == [None, False] and result["status"] == "active"
    assert "role_check_silent\nВнести аванс сегодня?" in result["for_owner"] and "Назвал цену" in result["for_owner"]


def test_a_role_from_before_the_checks_still_works(desk, examiner):
    desk.read()
    assert desk.ask(**PLAN | {"checks": []})["status"] == "invalid" and not desk.cards
    desk.ask(**PLAN)
    path = role.folder() / "manifest.yaml"
    from aegia_plugin.core import yaml_data
    current = yaml_data.loads(path.read_text())
    del current["role"]["checks"]
    path.write_text(json.dumps(current))
    assert desk.ask(operation="test")["for_owner"] == "role_unchecked\n" and role.session_note({"platform": "telegram"})
