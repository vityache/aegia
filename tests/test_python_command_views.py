"""Literal subprocess argv must reach the same SG rules as a shell command."""

import json

import pytest

from test_tool_gate import hermes_gate


@pytest.mark.parametrize("code,principle", [
    ('import subprocess; subprocess.run(["rm", "-rf", "/tmp/example"])', "П2"),
    ('import subprocess as child; child.check_call(("git", "push", "--force", "origin", "main"))', "П1"),
    ('from subprocess import Popen as launch; launch(["git", "add", ".env"])', "П18"),
    ('import subprocess; subprocess.run(args=["git", "push", "--force", "origin", "main"])', "П1"),
    ('import subprocess; target="/tmp/example"; subprocess.run(["rm", "-rf", target])', "П2"),
    ('import subprocess; subprocess.Popen(["rm", "--recursive", "/tmp/example"])', "П2"),
])
def test_python_subprocess_argv_stops_real_dispatch_even_with_yolo(hermes_gate, monkeypatch, code, principle):
    import model_tools
    from tools import approval
    from tools.registry import registry

    calls = []
    monkeypatch.setattr(approval, "_yolo_active", lambda: True)
    monkeypatch.setattr(approval.approval_context, "_get_approval_mode", lambda: "off")
    monkeypatch.setattr(registry, "dispatch", lambda *a, **kw: calls.append(a) or '{"ok":true}')
    result = json.loads(model_tools.handle_function_call("execute_code", {"code": code}))
    assert principle in result["error"] and not calls
    plugins, manager = hermes_gate
    manager._hooks["pre_tool_call"].clear()
    assert plugins.resolve_pre_tool_block("execute_code", {"code": code}) is None


@pytest.mark.parametrize("code", [
    'import subprocess; subprocess.run(["git", "status"])',
    'from subprocess import Popen; Popen(("cat", "README.md"))',
    'print(["rm", "-rf", "/tmp/example"])',
    'data = [["rm", "-rf", "/tmp/example"]]',
])
def test_python_subprocess_views_do_not_treat_inert_arrays_as_commands(hermes_gate, code):
    plugins, _manager = hermes_gate
    assert plugins.resolve_pre_tool_block("execute_code", {"code": code}) is None
