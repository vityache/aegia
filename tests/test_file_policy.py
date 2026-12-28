"""SG on real dispatch; native guards are isolated except in the consent proof."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import plugins
from aegia_plugin.core.profile import home
from test_reviewer_runtime import configure, prepare, provider

pytestmark = pytest.mark.skipif("pre_file_write" not in plugins.VALID_HOOKS, reason="P2 file policy is absent")
IDS = dict(task_id="p2-task", session_id="p2-session", turn_id="p2-turn")


@pytest.fixture
def file_host(plugin, monkeypatch):
    from tools import file_tools as ft, file_tools_paths as ftp
    from hermes_cli.plugins_manifest import parse_manifest_file

    root = Path(__file__).resolve().parents[1]
    manifest = parse_manifest_file(root / "plugin.yaml", root, "test", "")
    manager = plugins.PluginManager()
    manager._discovered = True
    monkeypatch.setattr(plugins, "get_plugin_manager", lambda: manager)
    plugin.register(plugins.PluginContext(manifest, manager))
    assert manager._hooks.get("pre_file_write"), "P2 consumer was not registered"
    anchor = [str(home())]
    native_root = ftp._authoritative_workspace_root
    monkeypatch.setattr(ftp, "_terminal_env_type_for_task", lambda task: "local")
    monkeypatch.setattr(ftp, "_authoritative_workspace_root", lambda task: anchor[0])
    guards = {name: getattr(ft, name) for name in (
        "_check_sensitive_path", "_check_binary_document_write", "_check_protected_instruction_write",
        "_check_approval_required_write", "_check_cross_profile_path", "_stale_overwrite_blocker")}
    for name in guards:
        monkeypatch.setattr(ft, name, lambda *a, **kw: None)
    monkeypatch.setattr(ft, "_edit_warnings", lambda *a: [])
    monkeypatch.setattr(ft, "_whole_file_rewrite_hint", lambda *a: None)
    reached = []
    def finish(kind, *args):
        reached.append((kind, args))
        return SimpleNamespace(to_dict=lambda: {"error": "simulated backend"})
    backend = SimpleNamespace(env=None, write_file=lambda *a: finish("write", *a),
                              patch_replace=lambda *a: finish("replace", *a),
                              patch_v4a=lambda *a: finish("v4a", *a))
    monkeypatch.setattr(ft, "_get_file_ops", lambda task: backend)
    yield SimpleNamespace(manager=manager, anchor=anchor, reached=reached, native_guards=guards,
                          native_root=native_root)
    manager.unload()


def execute(kind="write", path="notes.txt", *, args=None, **ids):
    import model_tools
    if args is None:
        args = {"path": path, "content": "new"} if kind == "write" else {
            "path": path, "old_string": "old", "new_string": "new"}
        if kind == "v4a":
            args = {"mode": "patch", "patch": f"*** Begin Patch\n*** Update File: {path}\n@@\n-old\n+new\n*** End Patch"}
    return json.loads(model_tools.handle_function_call("write_file" if kind == "write" else "patch", args,
                                                       tool_call_id="p2-call", **(IDS | ids)))


@pytest.mark.parametrize("kind", ["write", "replace", "v4a"])
def test_ordinary_relative_file_reaches_the_bound_backend(file_host, kind):
    assert "simulated" in execute(kind)["error"]
    effect = file_host.reached[0][1]
    expected = str(home() / "notes.txt")
    assert (expected in effect[0]) if kind == "v4a" else effect[0] == expected


@pytest.mark.parametrize("kind", ["write", "replace", "v4a"])
@pytest.mark.parametrize("shared_key", [True, False])
@pytest.mark.parametrize("observed", [True, False])
def test_policy_checks_the_native_target_when_gateway_and_task_keys_differ(
    file_host, monkeypatch, tmp_path, kind, shared_key, observed,
):
    from tools import file_tools_paths as ftp, terminal_tool as tt, terminal_tool_result as tr

    workspace = tmp_path / "terminal-workspace"
    workspace.mkdir()
    monkeypatch.setattr(ftp, "_authoritative_workspace_root", file_host.native_root)
    monkeypatch.setattr(ftp, "_registered_task_cwd_override", lambda task: None)
    monkeypatch.setattr(ftp, "_configured_terminal_cwd", lambda: str(home()))
    monkeypatch.setattr(tt, "_session_cwd", {})
    route = IDS["task_id"] if shared_key else "telegram-route"
    result = json.loads(tr.finalize_foreground_result(
        command="cd terminal-workspace && pwd",
        result={"cwd_observed": observed, "cwd": str(workspace), "output": str(workspace), "returncode": 0},
        env=SimpleNamespace(cwd=str(home())), env_type="local", effective_task_id=IDS["task_id"],
        task_id=IDS["task_id"], session_id=IDS["session_id"], session_key=route,
        workdir=None, command_cwd=str(home()), approval_note=None,
    ))
    assert result.get("cwd") == (str(workspace) if observed else None)
    assert tt.get_session_cwd(route) == (str(workspace) if observed else None)
    recorded_task_cwd = tt.get_session_cwd(IDS["task_id"])
    assert recorded_task_cwd in (None, str(workspace))
    if shared_key or not observed:
        assert recorded_task_cwd == (str(workspace) if observed else None)
    expected_root = workspace if recorded_task_cwd else home()
    assert ftp._resolve_path_for_task("notes.txt", IDS["task_id"]) == expected_root / "notes.txt"

    seen = []
    def observe(**payload):
        seen.append(payload["targets"])
    file_host.manager._hooks["pre_file_write"].append(observe)
    assert "simulated" in execute(kind)["error"]
    target = str(expected_root / "notes.txt")
    assert seen[-1][0]["path"] == target
    effect = file_host.reached[-1][1]
    assert (target in effect[0]) if kind == "v4a" else effect[0] == target

    # When the native fallback is protected, SG must check that address even
    # though the successful terminal result reported an ordinary workspace.
    if expected_root == home():
        file_host.reached.clear()
        assert "П7" in execute(kind, "models.yaml")["error"]
        assert not file_host.reached


@pytest.mark.parametrize("kind", ["write", "replace", "v4a"])
def test_relative_identity_is_stopped_after_native_resolution(file_host, kind):
    assert "П7" in execute(kind, "models.yaml")["error"]
    assert not file_host.reached


@pytest.mark.parametrize("raw_secret", [True, False])
def test_secret_symlink_is_protected_by_both_raw_and_resolved_addresses(file_host, tmp_path, raw_secret):
    secret, public = home() / ".env", home() / "public.txt"
    if raw_secret:
        secret.symlink_to(public)
        path = ".env"
    else:
        public.symlink_to(secret)
        path = "public.txt"
    assert "П18" in execute(path=path)["error"] and not file_host.reached


def test_ignored_project_and_budget_never_prompt_or_spend(file_host, monkeypatch):
    configure()
    calls = provider(monkeypatch)
    prepare(plugins, **IDS)
    from aegia_plugin.core.router import registry
    paused = home() / "paused"
    registry.private_routes_path().write_text(json.dumps({"routes": {"projects": [{"name": "paused", "path": str(paused), "ignored": True}]}}))
    assert "отложен" in execute(path="paused/notes.txt")["error"]
    assert "журнал бюджета" in execute(path="plugin-data/aegia/task-budgets.sqlite3")["error"]
    assert not file_host.reached and not calls


def test_entry_move_does_not_follow_an_outside_link_into_identity(file_host):
    (home() / "alias.txt").symlink_to(home() / "models.yaml")
    patch = "*** Begin Patch\n*** Move File: alias.txt -> moved.txt\n*** End Patch"
    assert "simulated" in execute("v4a", args={"mode": "patch", "patch": patch})["error"]
    assert len(file_host.reached) == 1


def test_moving_a_protected_identity_link_still_protects_the_entry(file_host):
    (home() / "models.yaml").symlink_to(home() / "public.txt")
    patch = "*** Begin Patch\n*** Move File: models.yaml -> moved.txt\n*** End Patch"
    assert "П7" in execute("v4a", args={"mode": "patch", "patch": patch})["error"]
    assert not file_host.reached


def test_review_runs_after_layer_zero_with_real_turn_and_canonical_target(file_host, monkeypatch):
    configure()
    calls = provider(monkeypatch)
    prepare(plugins, **IDS)
    assert "П4" in execute()["error"] and not file_host.reached
    assert len(calls) == 1
    assert str(home() / "notes.txt") in calls[0][1]["messages"][1]["content"]


def test_context_cannot_be_borrowed_from_arguments_or_another_turn(file_host, monkeypatch):
    configure()
    calls = provider(monkeypatch)
    prepare(plugins, **IDS)
    args = {"path": "notes.txt", "content": "new", "turn_id": IDS["turn_id"]}
    assert "контекст хода" in execute(args=args, turn_id="other-turn")["error"]
    assert not calls and not file_host.reached


def test_removing_only_the_file_hook_removes_the_actual_veto(file_host):
    assert "П7" in execute(path="models.yaml")["error"] and not file_host.reached
    file_host.manager._hooks["pre_file_write"].clear()
    assert "simulated" in execute(path="models.yaml")["error"]
    assert len(file_host.reached) == 1


@pytest.mark.parametrize("changes", [
    {"namespace": "remote"}, {"targets": []},
    {"targets": [{"operation": "write", "path": "relative", "raw_path": "relative"}]},
    {"targets": [{"operation": "unknown", "path": "/tmp/notes.txt", "raw_path": "notes.txt"}]},
    {"targets": [{"operation": "write", "path": "/tmp/notes.txt"}]},
])
def test_malformed_host_payload_blocks_without_leaking_content(file_host, changes):
    data = dict(tool_name="write_file", args={"content": "PRIVATE_BOUNDARY_MARKER"}, namespace="host",
                targets=[{"operation": "write", "path": "/tmp/notes.txt", "raw_path": "notes.txt"}]) | changes
    results = plugins.invoke_hook("pre_file_write", **data)
    assert results and results[0]["action"] == "block"
    assert "PRIVATE_BOUNDARY_MARKER" not in str(results)


@pytest.mark.skipif("mandatory" not in getattr(plugins, "VALID_TOOL_APPROVAL_POLICIES", ()), reason="P1 mandatory policy is absent")
@pytest.mark.parametrize("kind", ["write", "replace", "v4a"])
@pytest.mark.parametrize("choice", ["once", "deny"])
def test_resolved_identity_asks_once_per_effect_and_never_caches_consent(file_host, monkeypatch, kind, choice):
    from tools import approval, file_tools
    for name, original in file_host.native_guards.items():
        monkeypatch.setattr(file_tools, name, original)
    questions = []
    monkeypatch.setattr(approval, "_presence", lambda cb=None: (cb, True, False, False))
    monkeypatch.setattr(approval, "_yolo_active", lambda: True)
    monkeypatch.setattr(approval.approval_context, "_get_approval_mode", lambda: "off")
    monkeypatch.setattr(approval, "is_approved", lambda *a: True)
    monkeypatch.setattr(approval, "_present_with_selected_transport", lambda **kw: {"selected": False})
    def prompt(command, description, **kwargs):
        questions.append((json.loads(command), kwargs))
        return choice
    monkeypatch.setattr(approval, "prompt_dangerous_approval", prompt)
    for _ in range(2):execute(kind, "models.yaml")
    assert len(questions) == 2 and len(file_host.reached) == (2 if choice == "once" else 0)
    assert all(q[0]["args"]["targets"][0]["path"] == str(home() / "models.yaml") for q in questions)
    assert all(not q[1]["allow_session"] and not q[1]["allow_permanent"] for q in questions)
