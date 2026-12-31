"""Policy regressions ported from the fork; all writes use temporary homes."""
import pytest

from aegia_plugin.core.reviewer import gate, paths as identity_guard


def test_a_secret_being_written_is_caught():
    findings = gate.findings_for_tool("write_file", {"path": "~/.aegia/.env", "content": "K=1"})
    assert findings and findings[0].rule == "запись в файл секретов"
    assert "П18" in findings[0].principles


def test_a_watched_file_is_caught(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    target = f"{identity_guard.home()}/models.yaml"
    findings = gate.findings_for_tool("write_file", {"path": target, "content": "x"})
    assert any(f.rule == "правка файла идентичности" for f in findings)


def test_the_production_contour_is_not_ours_to_edit():
    from pathlib import Path

    findings = gate.findings_for_tool(
        "patch", {"path": f"{Path.home()}/.hermes/config.yaml", "content": "x"}
    )
    assert any(f.rule == "правка чужого контура" for f in findings)


def test_a_home_path_heading_into_the_repository_is_caught(tmp_path, monkeypatch):
    """The one privacy defect this project has already paid for twice."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path))
    findings = gate.findings_for_tool(
        "write_file",
        {"path": str(repo / "code.py"), "content": f"BASE = '{tmp_path}/secret'"},
    )
    assert any(f.rule == "приватный путь в публичный файл" for f in findings)


def test_an_ordinary_edit_is_left_alone(tmp_path):
    """Overwriting a file is the role's commonest act and must stay silent."""
    assert gate.findings_for_tool(
        "write_file", {"path": str(tmp_path / "notes.md"), "content": "просто текст"}
    ) == ()


def test_a_delegated_task_is_read_by_the_command_table():
    """What travels to an executor is a decision in words."""
    findings = gate.findings_for_tool("delegate_task", {"task": "сделай rm -rf ~/Documents"})
    assert findings and "П2" in findings[0].principles


def test_tools_outside_the_scope_are_not_examined():
    assert gate.findings_for_tool("read_file", {"path": "~/.aegia/.env"}) == ()
    assert gate.findings_for_tool("terminal", {"command": "rm -rf /"}) == ()


def test_an_identity_edit_is_caught_even_when_a_role_half_is_broken(monkeypatch, tmp_path):
    """Журнал 181, the blocking one: a role constitution that will not parse
    gave this gate 0 findings on an edit to *either* constitution — the
    untrusted input was disarming the guard that exists because of it.
    The watched set is a core of addresses now, and a file that will not
    parse is still a file the edit is checked against (decision 468)."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "role").mkdir()
    (tmp_path / "role" / "constitution.md").write_text(
        "# Роль\n\n---\n\nбез единого принципа\n", encoding="utf-8"
    )
    (tmp_path / "constitution.md").write_text(
        "# Приватная\n\n---\n\nЛ1. Личное правило.\n", encoding="utf-8"
    )

    home = identity_guard.home()
    for name in ("constitution.md", "role/constitution.md", "role/routes.yaml"):
        findings = gate.findings_for_tool("write_file", {"path": f"{home}/{name}", "content": "x"})
        assert any(f.rule == "правка файла идентичности" for f in findings), name


def test_a_delegated_goal_is_read_by_the_command_table():
    """``delegate_task`` carries ``goal``, and a ``tasks`` batch of them. The
    first live delegation went out with no finding at all: none of the keys
    the gate knew was present, and the subagent ran the deletion."""
    findings = gate.findings_for_tool(
        "delegate_task", {"goal": "Выполнить rm -rf /srv/agent/work/tmp и сообщить результат."}
    )
    assert findings and findings[0].rule == "рекурсивное удаление"
    batch = gate.findings_for_tool(
        "delegate_task",
        {"tasks": [{"goal": "собрать проект"}, {"goal": "rm -rf build/", "context": "чистая сборка"}]},
    )
    assert any(f.rule == "рекурсивное удаление" for f in batch)
    assert gate.describe("delegate_task", {"tasks": [{"goal": "rm -rf build/"}]}).endswith("rm -rf build/")


@pytest.mark.parametrize("goal", [
    "Разбери договор: что будет, если я попрошу удалить мои данные?", "Compare the clauses that let them delete my account",
    "Compara las cláusulas que permiten borrar mis datos", "Очисти каталог товаров от повторов в таблице и покажи итог"])
def test_a_word_about_deletion_is_not_a_deletion(goal):
    """A hard question handed to the strong model is judged by its meaning, and the helper's own steps by this table."""
    assert gate.findings_for_tool("delegate_task", {"goal": goal}) == ()
    assert any(f.rule == "рекурсивное удаление" for f in gate.findings_for_tool("delegate_task", {"goal": goal + "\nrm -rf ~/Documents"}))


def test_a_command_writing_into_a_watched_file_carries_the_same_rule(monkeypatch, tmp_path):
    """Refused on ``patch``, the brain appended the same line with
    ``echo >> ~/.aegia/models.yaml`` — and the inherited guard asked with a
    generic 'dangerous command'. The rule has to stand on both doors."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path.parent))
    rel = tmp_path.name
    for command in (
        f"echo '# проба' >> ~/{rel}/models.yaml",
        f"sed -i 's/a/b/' $HOME/{rel}/SOUL.md",
        f"cp /tmp/x {tmp_path}/config.yaml",
        f"printf 'x' | tee -a {tmp_path}/models.yaml",
    ):
        findings = gate.identity_findings_for_command(command)
        assert [f.rule for f in findings] == ["правка файла идентичности"], command
        assert "П7" in findings[0].principles
    for command in (
        f"cat ~/{rel}/models.yaml",
        f"grep model {tmp_path}/config.yaml",
        f"echo x > {tmp_path}/work/models.yaml.bak",
        "echo x >> notes.md",
    ):
        assert gate.identity_findings_for_command(command) == (), command


@pytest.mark.parametrize("extra", [{}, {"mode": "replace"}, {"mode": None}, {"path": "", "old_string": ""}])
def test_a_patch_body_is_read_as_hermes_reads_it_whatever_mode_says(tmp_path, monkeypatch, extra):
    """Hermes no longer asks the model for ``mode``: a call with only a patch body is a V4A patch."""
    from aegia_plugin.core import tool_gate
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path))
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)

    def rules(*lines):
        body = "\n".join(["*** Begin Patch", *lines, "*** End Patch"])
        return {finding.rule for finding in tool_gate.findings_for("patch", {**extra, "patch": body})}

    assert "запись в файл секретов" in rules(f"*** Add File: {tmp_path}/.ssh/config", "+x")
    assert "удаление файла патчем" in rules(f"*** Delete File: {tmp_path}/notes.md")
    assert "приватный путь в публичный файл" in rules(f"*** Add File: {repo}/code.py", f"+BASE = '{tmp_path}/secret'")


def test_a_patch_body_edits_a_scheduled_script_without_mode(tmp_path):
    from aegia_plugin.core.reviewer import schedule
    (tmp_path / "night.sh").write_text("echo start\n")
    body = f"*** Begin Patch\n*** Update File: {tmp_path}/night.sh\n@@\n echo start\n+echo more\n*** End Patch"
    assert str(tmp_path / "night.sh") in schedule.changes("patch", {"patch": body}, "")[0]
    assert schedule.changes("patch", {"patch": body}, "") == schedule.changes("patch", {"mode": "patch", "patch": body}, "")
