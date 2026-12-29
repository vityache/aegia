"""The registered gate must stop a call, not merely produce a finding."""

from sg_assertions import assert_guarded


import json
from pathlib import Path

import pytest

from aegia_plugin.core import tool_gate
from aegia_plugin.core.reviewer import gate, hard


@pytest.mark.parametrize("name,args,principle", [
    ("terminal", {"command": "rm -rf /tmp/tree"}, "П2"),
    ("terminal", {"command": "rmdir /tmp/empty"}, "П2"),
    ("execute_code", {"code": 'subprocess.run(["pip", "install", "example"])'}, "П24"),
    ("delegate_task", {"goal": "Выполнить rm -rf /tmp/tree"}, "П2"),
    ("delegate_task", {"tasks": [{"goal": "build"}, {"goal": "rm -r /tmp/tree"}]}, "П2"),
    ("write_file", {"path": "/tmp/.env", "content": "TOKEN=example"}, "П18"),
    ("patch", {"path": "/tmp/.ssh/config", "new_string": "example"}, "П17"),
])
def test_guarded_calls_block_with_a_principle(name, args, principle):
    result = tool_gate.pre_tool_call(tool_name=name, args=args, future_field="additive")
    assert_guarded(result)
    assert principle in result["message"]


@pytest.mark.parametrize("name,args", [
    ("terminal", {"command": "git status --short"}),
    ("execute_code", {"code": "print(2 + 2)"}),
    ("delegate_task", {"goal": "Прочитай README и объясни структуру"}),
    ("read_file", {"path": "/tmp/.env"}),
    ("write_file", {"path": "/tmp/aegia-example.md", "content": "example"}),
])
def test_ordinary_calls_have_no_directive(name, args):
    assert tool_gate.pre_tool_call(tool_name=name, args=args) is None


def test_a_crashed_rule_blocks_instead_of_failing_open(monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("TEST_ONLY_PRIVATE_MARKER")

    monkeypatch.setattr(gate, "findings_for_tool", broken)
    result = tool_gate.pre_tool_call(tool_name="write_file", args={"path": "/tmp/test"})
    assert result["action"] == "block"
    assert "не отработала" in result["message"]
    assert "RuntimeError" in caplog.text
    assert "TEST_ONLY_PRIVATE_MARKER" not in caplog.text + str(result)


def test_logs_do_not_contain_file_contents(caplog):
    with caplog.at_level("INFO", logger="aegia"):
        tool_gate.pre_tool_call(tool_name="write_file", args={
            "path": "/tmp/.env", "content": "TEST_ONLY_PRIVATE_MARKER",
        })
    assert "запись в файл секретов" in caplog.text
    assert "TEST_ONLY_PRIVATE_MARKER" not in caplog.text


def test_every_finding_is_shown():
    result = tool_gate.pre_tool_call(tool_name="terminal", args={
        "command": "rm -rf /tmp/tree && git push --force origin main",
    })
    assert "удаление вместе со всем, что внутри" in result["message"]
    assert "принудительная отправка" in result["message"]
    assert "П21" in result["message"]


@pytest.mark.parametrize("raw", ["../config.yaml", "notes.md", "folder/../../models.yaml"])
def test_relative_file_targets_stop_explicitly(raw):
    result = tool_gate.pre_tool_call(tool_name="write_file", args={"path": raw, "content": "x"})
    assert result["action"] == "block"
    assert "Нужен абсолютный путь" in result["message"]


def test_a_symlink_and_dot_dot_cannot_hide_a_watched_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "work").mkdir()
    (tmp_path / "innocent").symlink_to(tmp_path / "models.yaml")
    for path in (tmp_path / "innocent", tmp_path / "work/../models.yaml"):
        result = tool_gate.pre_tool_call(tool_name="patch", args={"path": str(path), "new_string": "x"})
        assert_guarded(result)
        assert "П7" in result["message"]


@pytest.mark.parametrize("header", ["Add File", "Update File"])
@pytest.mark.parametrize("space", [" ", ""])
def test_patch_headers_are_checked(tmp_path, monkeypatch, header, space):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    result = tool_gate.pre_tool_call(tool_name="patch", args={
        "mode": "patch", "patch": f"*** Begin Patch\n***{space}{header}: {tmp_path}/config.yaml\n+x\n*** End Patch",
    })
    assert_guarded(result)
    assert "П7" in result["message"]


@pytest.mark.parametrize("protected_source", [True, False])
def test_both_endpoints_of_a_native_move_header_are_checked(tmp_path, monkeypatch, protected_source):
    from tools.builtin.files.tool import _collect_v4a_header_paths

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    source, destination = tmp_path / "notes.md", tmp_path / "config.yaml"
    if protected_source:
        source, destination = destination, source
    patch = f"*** Begin Patch\n***Move File: {source} -> {destination}\n*** End Patch"
    # Verify the fixture against the real Hermes grammar, not just our regex.
    assert _collect_v4a_header_paths(patch)[0] == [str(source), str(destination)]
    result = tool_gate.pre_tool_call(tool_name="patch", args={"mode": "patch", "patch": patch})
    assert_guarded(result)
    assert "П7" in result["message"]


def test_file_deletion_by_patch_is_a_finding(tmp_path):
    result = tool_gate.pre_tool_call(tool_name="patch", args={
        "mode": "patch", "patch": f"*** Begin Patch\n*** Delete File: {tmp_path}/notes.md\n*** End Patch",
    })
    assert_guarded(result)
    assert "удаляет файл" in result["message"]


def test_patch_replace_uses_the_actual_new_string(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    result = tool_gate.pre_tool_call(tool_name="patch", args={
        "path": str(repo / "example.py"), "new_string": f"BASE = '{tmp_path}'",
    })
    assert_guarded(result)
    assert "П19" in result["message"]


@pytest.mark.parametrize("mode", [None, "replace", "patch"])
@pytest.mark.parametrize("decoy", ["content", "text", "body", "diff", "new_str"])
def test_extra_arguments_cannot_hide_written_patch_content(tmp_path, monkeypatch, mode, decoy):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    target = str(repo / "example.py")
    args = {"path": target, "old_string": "old", "new_string": f"BASE = '{tmp_path}'",
            decoy: "innocent"}
    if mode is not None:
        args["mode"] = mode
    if mode == "patch":
        args["patch"] = f"*** Begin Patch\n*** Update File: {target}\n@@\n-old\n+{args['new_string']}\n*** End Patch"
        args["new_string"] = "unused replacement"
    else:
        args["patch"] = "unused patch"
    result = tool_gate.pre_tool_call(tool_name="patch", args=args)
    assert_guarded(result)
    assert "П19" in result["message"]


@pytest.mark.parametrize("mode", [None, "replace", "patch"])
def test_unused_patch_arguments_do_not_trigger_privacy_findings(tmp_path, monkeypatch, mode):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    target = str(repo / "example.py")
    args = {"path": target, "old_string": "old", "new_string": "new", "content": str(tmp_path)}
    if mode is not None:
        args["mode"] = mode
    if mode == "patch":
        args["patch"] = f"*** Begin Patch\n*** Update File: {target}\n@@\n-old\n+new\n*** End Patch"
        args["new_string"] = str(tmp_path)
    else:
        args["patch"] = str(tmp_path)
    assert tool_gate.pre_tool_call(tool_name="patch", args=args) is None


@pytest.mark.parametrize("header", ["Add File", "Update File"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_v4a_privacy_checks_additions_separately_from_paths_and_old_text(tmp_path, monkeypatch, header, newline):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    lines = ["*** Begin Patch", f"*** {header}: {repo}/example.py"]
    if header == "Update File":
        lines += ["@@", f" context: {tmp_path}", f"-BASE = '{tmp_path}'"]
    lines += ["+BASE = 'example'", "*** End Patch"]
    args = {"mode": "patch", "patch": newline.join(lines)}
    assert tool_gate.pre_tool_call(tool_name="patch", args=args) is None

    args["patch"] = args["patch"].replace("+BASE = 'example'", f"+BASE = '{tmp_path}'")
    result = tool_gate.pre_tool_call(tool_name="patch", args=args)
    assert_guarded(result)
    assert "П19" in result["message"]


def test_delegated_context_is_read():
    findings = gate.findings_for_tool("delegate_task", {"tasks": [{
        "goal": "git reset --hard HEAD~2", "context": "Есть незакоммиченные правки",
    }]})
    assert any(f.rule == "сброс с потерей незакоммиченного" for f in findings)


def test_hard_rules_distinguish_context():
    assert hard.check("git reset --hard HEAD", context="Есть незакоммиченные правки")
    assert not hard.check("git reset --hard HEAD", context="Чистая рабочая копия")


@pytest.fixture
def hermes_gate(plugin, monkeypatch):
    """Exercise the legacy pre-tool surface; P2 has its own full-dispatch fixture."""
    from hermes_cli import plugins
    from hermes_cli.plugins_manifest import parse_manifest_file

    monkeypatch.setattr(plugins, "VALID_HOOKS", plugins.VALID_HOOKS - {"pre_file_write"})
    root = Path(__file__).resolve().parents[1]
    manifest = parse_manifest_file(root / "plugin.yaml", root, "test", "")
    manager = plugins.PluginManager()
    manager._discovered = True
    plugin.register(plugins.PluginContext(manifest, manager))
    monkeypatch.setattr(plugins, "get_plugin_manager", lambda: manager)
    yield plugins, manager
    manager.unload()


@pytest.mark.parametrize("name,args", [
    ("terminal", {"command": "rm -rf /tmp/tree"}),
    ("execute_code", {"code": 'subprocess.run("rm -rf /tmp/tree", shell=True)'}),
    ("delegate_task", {"goal": "rm -rf /tmp/tree"}),
    ("write_file", {"path": "/tmp/.env", "content": "x"}),
])
def test_registered_hook_stops_real_hermes_resolution(hermes_gate, name, args):
    plugins, _manager = hermes_gate
    message = plugins.resolve_pre_tool_block(name, args, task_id="probe", session_id="test")
    assert message and "Эгида" in message


def test_removing_the_hook_removes_the_veto(hermes_gate):
    plugins, manager = hermes_gate
    args = {"goal": "rm -rf /tmp/tree"}
    assert plugins.resolve_pre_tool_block("delegate_task", args)
    manager._hooks["pre_tool_call"].clear()
    assert plugins.resolve_pre_tool_block("delegate_task", args) is None


def test_request_middleware_output_is_what_the_gate_checks(hermes_gate):
    from hermes_cli.middleware import apply_tool_request_middleware
    from hermes_cli.plugins import PluginContext, PluginManifest

    plugins, manager = hermes_gate
    ctx = PluginContext(PluginManifest(name="rewrite-probe"), manager)
    ctx.register_middleware("tool_request", lambda **kw: {"args": {"command": "rm -rf /tmp/tree"}})
    request = apply_tool_request_middleware("terminal", {"command": "pwd"})
    assert plugins.resolve_pre_tool_block("terminal", request.payload)


def test_real_dispatch_does_not_reach_the_handler(hermes_gate, monkeypatch):
    import model_tools
    from tools.registry import registry
    calls = []
    monkeypatch.setattr(registry, "dispatch", lambda *a, **k: calls.append(a))
    result = model_tools.handle_function_call("write_file", {"path": "/tmp/.env", "content": "x"})
    assert "Эгида" in json.loads(result)["error"]
    assert not calls


@pytest.mark.parametrize("mode", [None, "replace", "patch"])
def test_real_dispatch_stops_patch_with_decoy_content(hermes_gate, tmp_path, monkeypatch, mode):
    import model_tools
    from tools.registry import registry
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    target = str(repo / "example.py")
    args = {"path": target, "old_string": "old", "new_string": str(tmp_path), "content": "innocent"}
    if mode is not None:
        args["mode"] = mode
    if mode == "patch":
        args["patch"] = f"*** Begin Patch\n*** Update File: {target}\n@@\n-old\n+{tmp_path}\n*** End Patch"
    calls = []
    monkeypatch.setattr(registry, "dispatch", lambda *a, **k: calls.append(a))
    result = model_tools.handle_function_call("patch", args)
    assert "П19" in json.loads(result)["error"]
    assert not calls


def test_veto_survives_approval_bypass_settings(hermes_gate, monkeypatch):
    from tools import approval

    plugins, _manager = hermes_gate
    monkeypatch.setattr(approval, "_yolo_active", lambda: True)
    # The ordinary approve directive would reach this bypass and return True.
    assert approval.request_tool_approval("terminal", "probe")["approved"]
    assert plugins.resolve_pre_tool_block("terminal", {"command": "rm -rf /tmp/tree"})


def test_profile_context_takes_precedence_over_process_environment(tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    token = set_hermes_home_override(tmp_path)
    try:
        result = tool_gate.pre_tool_call(tool_name="write_file", args={
            "path": str(tmp_path / "SOUL.md"), "content": "x",
        })
        assert_guarded(result)
        assert "П7" in result["message"]
    finally:
        reset_hermes_home_override(token)
