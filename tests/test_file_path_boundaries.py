"""Use native path semantics to catch unsafe guesses before file dispatch."""

import json

import pytest

from test_tool_gate import hermes_gate
from sg_assertions import assert_guarded


@pytest.fixture
def native_local_paths(_isolated_home, monkeypatch):
    from tools import file_tools_paths

    # A real profile home differs from the process home. No backend is started.
    (_isolated_home / "home").mkdir()
    monkeypatch.setenv("TERMINAL_HOME_MODE", "profile")
    monkeypatch.setattr(file_tools_paths, "_terminal_env_type_for_task", lambda task_id: "local")
    monkeypatch.setattr(file_tools_paths, "_authoritative_workspace_root", lambda task_id: str(_isolated_home))
    return _isolated_home, file_tools_paths._resolve_path_for_task


def dispatch_without_writing(monkeypatch, name, args):
    import model_tools
    from tools.registry import registry
    reached = []
    monkeypatch.setattr(registry, "dispatch", lambda *a, **kw: reached.append((a, kw)) or '{}')
    result = json.loads(model_tools.handle_function_call(name, args, task_id="path-boundary-test"))
    return result, reached


@pytest.mark.parametrize("name,mode", [
    ("write_file", None), ("patch", "replace"),
    ("patch", "update"), ("patch", "move"),
])
def test_profile_tilde_cannot_be_checked_against_process_home(
    hermes_gate, native_local_paths, monkeypatch, name, mode,
):
    home, resolve = native_local_paths
    raw = "~/../models.yaml"
    assert resolve(raw, "path-boundary-test") == home / "models.yaml"
    args = {"path": raw, "content": "new", "old_string": "old", "new_string": "new"}
    if mode in {"update", "move"}:
        header = (f"*** Update File: {raw}\n@@\n-old\n+new" if mode == "update"
                  else f"*** Move File: {home}/notes.md -> {raw}")
        args = {"mode": "patch", "patch": f"*** Begin Patch\n{header}\n*** End Patch"}
    result, reached = dispatch_without_writing(monkeypatch, name, args)
    assert "Нужен абсолютный путь" in result.get("error", "")
    assert not reached
    # The refusal must come from the registered hook, not native validation.
    plugins, manager = hermes_gate
    manager._hooks["pre_tool_call"].clear()
    assert plugins.resolve_pre_tool_block(name, args, task_id="path-boundary-test") is None


@pytest.mark.parametrize("name", ["write_file", "patch"])
@pytest.mark.parametrize("prefix", [" ", "\t"])
def test_leading_whitespace_must_not_turn_a_relative_path_into_an_absolute_one(
    hermes_gate, native_local_paths, monkeypatch, name, prefix,
):
    home, resolve = native_local_paths
    raw = prefix + "/../models.yaml"
    assert resolve(raw, "path-boundary-test") == home / "models.yaml"
    args = {"path": raw, "content": "new", "old_string": "old", "new_string": "new"}
    result, reached = dispatch_without_writing(monkeypatch, name, args)
    assert "Нужен абсолютный путь" in result.get("error", "")
    assert not reached


@pytest.mark.parametrize("name", ["write_file", "patch"])
def test_whitespace_only_file_path_is_an_unresolved_target(hermes_gate, monkeypatch, name):
    args = {"path": " ", "content": "new", "old_string": "old", "new_string": "new"}
    result, reached = dispatch_without_writing(monkeypatch, name, args)
    assert "Нужен абсолютный путь" in result.get("error", "")
    assert not reached


@pytest.mark.parametrize("name", ["write_file", "patch"])
def test_trailing_space_names_a_different_unprotected_file(hermes_gate, native_local_paths, name):
    home, resolve = native_local_paths
    raw = str(home / "models.yaml ")
    assert resolve(raw, "path-boundary-test") == home / "models.yaml "
    plugins, _manager = hermes_gate
    args = {"path": raw, "content": "new", "old_string": "old", "new_string": "new"}
    assert plugins.resolve_pre_tool_block(name, args, task_id="path-boundary-test") is None


@pytest.mark.parametrize("header", ["Update", "Move"])
def test_v4a_header_whitespace_still_uses_the_native_stripped_target(native_local_paths, header):
    from aegia_plugin.core import tool_gate
    from tools.builtin.files.tool import _collect_v4a_header_paths

    home, _resolve = native_local_paths
    target = str(home / "models.yaml")
    line = f"*** Update File:  {target} " if header == "Update" else f"*** Move File: {home}/notes.md ->  {target} "
    patch = f"*** Begin Patch\n{line}\n*** End Patch"
    assert target in _collect_v4a_header_paths(patch)[0]
    result = tool_gate.pre_tool_call(tool_name="patch", args={"mode": "patch", "patch": patch})
    assert_guarded(result)
    assert "П7" in result["message"]
