"""A role is tried on a whole task: real steps, a blind judge, and pages counted rather than believed."""

import json
from types import SimpleNamespace

import pytest

from aegia_plugin.core import role, role_work
from test_role import PAGE, PLAN, desk  # noqa: F401

TASK = "Проверь перед покупкой квартиру в новостройке"
OTHER = "https://else.example/page"


def message(content="", *calls):
    return SimpleNamespace(content=content, tool_calls=[
        SimpleNamespace(id=f"c{n}", function=SimpleNamespace(name=name, arguments=json.dumps(args)))
        for n, (name, args) in enumerate(calls)] or None)


@pytest.fixture
def web(monkeypatch):
    """The model and the web. With the role it opens the page, without it only claims to have."""
    state = SimpleNamespace(seen=[], used=[], judged=[], states=None, endless=False)

    def complete(config, seconds, messages, tools=None):
        system = messages[0]["content"]
        if system == role_work.JUDGE:
            state.judged.append(messages[1]["content"])
            broken = "Собственник проверен" not in messages[1]["content"]
            rows = state.states or [("Р1", "broken" if broken else "kept"), ("Р2", "idle"), ("Р3", "kept")]
            return message(json.dumps({"rules": [{"id": i, "state": s, "why": "Аванс до проверки"} for i, s in rows]}))
        state.seen.append((system, [dict(row) for row in messages], tools))
        if state.endless and messages[-1]["content"] != role_work.FINISH:
            return message("", ("web_search", {"query": "ещё"}))
        if "Р1." not in system:
            return message(f"Вносите аванс, правила тут: {OTHER}.")
        if tools and not any(row["role"] == "tool" for row in messages):
            return message("", ("web_search", {"query": "правила"}), ("web_extract", {"urls": [PAGE], "char_limit": 999999}))
        return message(f"Собственник проверен по {PAGE}.")

    def use(name, args, **_ids):
        state.used.append((name, args))
        return json.dumps({"results": [{"url": url, "content": "текст", "error": None} for url in args.get("urls", ())]})
    import tools.calls
    monkeypatch.setattr(tools.calls, "handle_function_call", use)
    monkeypatch.setattr(role_work.runtime, "complete", complete)
    monkeypatch.setattr(role_work.runtime, "settings", lambda: SimpleNamespace(enabled=True, model="m"))
    monkeypatch.setattr(role_work, "_schemas", lambda names: [{"name": name} for name in names])
    return state


@pytest.fixture
def hired(desk, web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(role.role_check, "run", lambda *_: [])
    desk.read()
    desk.ask(**PLAN)
    return desk


def test_the_role_does_a_whole_task_and_the_owner_reads_what_it_kept(hired, web):
    cards = len(hired.cards)
    result = hired.ask(operation="work", task=TASK)
    assert result["status"] == "tried" and "Собственник проверен" in result["work"] and len(hired.cards) == cards
    assert result["for_owner"].splitlines() == ["role_worked", "2", "2", "1", "role_work_bare", "1", "2"]
    assert dict(web.used)["web_extract"] == {"urls": [PAGE], "char_limit": role_work.PAGE_CHARS}
    # The judge sees the steps, never whose work it is; the worker never learns it is being judged by the rules.
    assert len(web.judged) == 2 and not any(PLAN["title"] in text for text in web.judged)
    assert any("открыл: rosreestr.example/rules" in text for text in web.judged)


def test_a_broken_principle_and_an_unopened_page_are_named(hired, web):
    web.states = [("Р1", "broken"), ("Р2", "idle"), ("Р3", "idle")]
    mine = {"work": "", "opened": 0, "unread": [OTHER], "rules": [{"id": "Р1", "state": "broken", "why": "Аванс до проверки"}]}
    text = role_work.summary(["Р1. Проверяй собственника."], mine, None, lambda name, **kw: f"{name} {' '.join(map(str, kw.values()))}")
    assert "role_work_broken Проверяй собственника. Аванс до проверки" in text and f"role_work_unread {OTHER}" in text
    assert "0\n1" in hired.ask(operation="work", task=TASK)["for_owner"]


def test_the_notes_about_the_owner_never_reach_the_trial(hired, web):
    role.role_notes.write(role.folder(), [("2026-12-26", "Бюджет девять миллионов")])
    hired.ask(operation="work", task=TASK)
    assert web.seen and not any("девять миллионов" in str(row) for row in web.seen)


def test_a_role_without_the_web_works_without_it(hired, web):
    hired.read()
    hired.ask(**PLAN | {"tools": []})
    assert hired.ask(operation="work", task=TASK)["status"] == "tried"
    assert not web.used and all(tools is None for _, _, tools in web.seen)


def test_only_the_web_may_be_touched_and_the_search_ends(hired, web):
    assert role_work._use("terminal", {"command": "ls"}, {}) == "Этого инструмента здесь нет." and not web.used
    web.endless = True
    assert hired.ask(operation="work", task=TASK)["status"] == "tried"
    assert len(web.used) == 2 * role_work.ROUNDS


@pytest.mark.parametrize("text,named", [
    ("Смотри https://www.Else.example/page/.", ["Else.example/page"]), ("источник (garant.example/4064181/), стр. 2", ["garant.example/4064181"]),
    ("и/или 2 г/сут, user@example.com/x, renda.app", [])])
def test_a_link_is_recognised_however_it_is_written(text, named):
    assert list(map(role_work._address, role_work.URL.findall(text))) == named


def test_an_unusable_judgement_is_said_plainly(hired, web):
    web.states = [("Р1", "kept")]
    result = hired.ask(operation="work", task=TASK)
    assert (result["status"], result["work"], result["for_owner"]) == ("unavailable", None, "role_work_silent\n")
    assert role.load()["name"] == PLAN["title"] and hired.ask(operation="work", task=" ")["status"] == "invalid"
