"""An ordinary request must reach the skill and the program that can serve it."""

import json
import os

from test_stand import stand

from aegia_plugin.core import capabilities


def skill(root, name, commands, platforms="[linux, macos, windows]"):
    path = root / "skills" / "group" / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nname: {name}\ndescription: Fixture.\nplatforms: {platforms}\n"
                    f"prerequisites:\n  commands: [{', '.join(commands)}]\n---\n# {name}\n")


def program(folder, name, body="exit 0"):
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def test_everyday_toolsets_exist_in_the_pinned_hermes():
    import toolsets

    assert set(capabilities.EVERYDAY) <= set(toolsets.TOOLSETS)


def test_note_reports_programs_as_this_process_sees_them(_isolated_home, tmp_path, monkeypatch):
    skill(_isolated_home, "mail", ["fixture-mail", "fixture-absent"])
    skill(_isolated_home, "elsewhere", ["fixture-mac"], "[macos]" if os.name != "darwin" else "[windows]")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert capabilities.programs() == ([], ["fixture-absent", "fixture-mail"])
    program(tmp_path / "bin", "fixture-mail")
    assert capabilities.programs() == (["fixture-mail"], ["fixture-absent"])
    note = capabilities.session_note({"platform": "telegram"})
    assert "доступные в терминале: fixture-mail." in note and "не найдены: fixture-absent." in note
    assert len(note) <= capabilities.MAX_CHARS
    assert capabilities.session_note({"platform": "cron"}) == ""


def test_unreadable_skill_does_not_hide_the_others(_isolated_home):
    skill(_isolated_home, "good", ["fixture-good"])
    broken = _isolated_home / "skills/group/broken/SKILL.md"
    broken.parent.mkdir()
    broken.write_bytes(b"---\nprerequisites: [\xff\n---\n")
    assert "fixture-good" in capabilities.programs()[1]


def test_mail_question_is_answered_through_the_skill_and_the_program(tmp_path):
    def configure(home, env):
        env["AEGIA_STAND_AGENT_TOOLS"] = "1"
        program(home / "owner-bin", "himalaya", "echo 'STAND-LETTER from stand@example.invalid'")
        # Like the service: system programs first, the owner's own programs last.
        env["PATH"] = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin", str(home / "owner-bin")])
        path = home / "config.yaml"
        profile = json.loads(path.read_text())
        profile["platform_toolsets"]["telegram"] = list(capabilities.EVERYDAY)
        profile["tools"]["tool_search"] = {"enabled": "off"}
        path.write_text(json.dumps(profile))

    def exercise(home, gateway):
        since = stand.call(stand.PORT, "/ctl/state")["seq"]
        stand.call(stand.PORT, "/ctl/model-choices", [
            {"name": "skill_view", "args": {"name": "himalaya"}},
            {"name": "terminal", "args": {"command": "himalaya envelope list -s 1"}},
            {"text": "Последнее письмо найдено."},
        ])
        stand.call(stand.PORT, "/ctl/message", {"text": "Какое последнее письмо во входящих?"})
        stand.wait_reply(stand.PORT, since, 60, gateway, "Последнее письмо найдено")
        stand.wait_idle(home, 40, gateway)
        calls = [e for e in stand.call(stand.PORT, f"/ctl/events?since={since}")
                 if e["dir"] == "model_evidence" and e["tools"]]
        first = calls[0]
        assert {"skills_list", "skill_view", "terminal", "read_file", "clarify", "memory"} <= set(first["tools"])
        system = "\n".join(str(m["content"]) for m in first["messages"] if m["role"] == "system")
        assert capabilities.GUIDANCE in system
        assert "- himalaya:" in system
        assert "himalaya" in system.split("Программы для навыков, уже доступные в терминале:")[1].splitlines()[0]
        results = [m["content"] for m in calls[-1]["messages"] if m["role"] == "tool"]
        assert "envelope list" in results[0] and "STAND-LETTER" in results[1]

    stand.run(tmp_path / "run", messages=[], configure=configure, exercise=exercise)


def test_profile_must_forbid_hermes_installing_on_its_own(_isolated_home):
    config = _isolated_home / "config.yaml"
    config.write_text("{}\n")
    assert capabilities.self_installs_allowed()
    config.write_text("security: {allow_lazy_installs: false}\n")
    assert not capabilities.self_installs_allowed()


def test_a_question_is_skipped_in_the_owners_language(tmp_path):
    from test_pictures import configure
    import sqlite3

    def exercise(home, gateway):
        since = stand.call(stand.PORT, "/ctl/state")["seq"]
        stand.call(stand.PORT, "/ctl/model-choices", [
            {"name": "clarify", "args": {"questions": [{"question": "Какая страна?", "choices": ["Чили", "Перу"]}]}},
            {"text": "Вопрос пропущен."}, {"text": "Обычное сообщение."}])
        stand.call(stand.PORT, "/ctl/message", {"text": "Помоги с поездкой"})
        card = stand.wait_reply(stand.PORT, since, 60, gateway, "Какая страна?")
        assert "«пропустить»" in card and "skip" not in card
        stand.call(stand.PORT, "/ctl/message", {"text": "Пропустить."})
        stand.wait_reply(stand.PORT, since, 60, gateway, "Вопрос пропущен")
        stand.wait_idle(home, 40, gateway)
        # Without a question on the screen the same word is just a message.
        stand.call(stand.PORT, "/ctl/message", {"text": "Пропустить."})
        stand.wait_reply(stand.PORT, since, 60, gateway, "Обычное сообщение")
        stand.wait_idle(home, 40, gateway)
        rows = sqlite3.connect(home / "state.db").execute("select role, content from messages order by id").fetchall()
        assert [json.loads(text)["responses"][0]["status"] for role, text in rows if role == "tool"] == ["skipped"]
        assert [text for role, text in rows if role == "user"][-1].endswith("Пропустить.")

    def russian(home, env):
        configure(home, env)
        config = json.loads((home / "config.yaml").read_text())
        config.setdefault("display", {})["language"] = "ru"
        (home / "config.yaml").write_text(json.dumps(config))

    stand.run(tmp_path / "run", messages=[], configure=russian, exercise=exercise)
