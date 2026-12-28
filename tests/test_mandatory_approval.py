"""P1 policy contracts; run through scripts/test.sh on the isolated P1 stand."""

import json
import os

import pytest

from hermes_cli import plugins
from aegia_plugin.core import approvals
from test_tool_gate import hermes_gate

SUPPORTED = "mandatory" in getattr(plugins, "VALID_TOOL_APPROVAL_POLICIES", ())
requires_p1 = pytest.mark.skipif(not SUPPORTED, reason="P1 mandatory approval policy is absent from stock Hermes")


def test_required_p1_stand_advertises_the_policy():
    assert not os.environ.get("AEGIA_REQUIRE_P1") or SUPPORTED


def test_stock_approve_is_not_used_as_mandatory_consent(monkeypatch):
    monkeypatch.setattr(plugins, "VALID_TOOL_APPROVAL_POLICIES", frozenset(), raising=False)
    assert approvals.mandatory("owner rule", "probe")["action"] == "block"


def test_hook_context_cannot_use_slash_command_choice_surface():
    from hermes_cli.plugin_choices import ask_choice

    assert ask_choice("Confirm this action?", ["once", "deny"]) is None


@pytest.fixture
def human(monkeypatch):
    from tools import approval as a

    seen = []
    monkeypatch.setattr(a, "_presence", lambda cb=None: (cb, True, False, False))
    monkeypatch.setattr(a, "_yolo_active", lambda: True)
    monkeypatch.setattr(a.approval_context, "_get_approval_mode", lambda: "off")
    monkeypatch.setattr(a, "is_approved", lambda *a: True)
    monkeypatch.setattr(a, "_present_with_selected_transport", lambda **kw: {"selected": False})

    def prompt(command, description, **kwargs):
        seen.append((command, description, kwargs))
        return "once"

    def forbidden(*a, **kw):
        raise AssertionError("mandatory policy reached a bypass, smart verdict or persistence")

    monkeypatch.setattr(a, "prompt_dangerous_approval", prompt)
    monkeypatch.setattr(a, "_run_approval_gate", forbidden)
    monkeypatch.setattr(a, "_persist_choice", forbidden)
    monkeypatch.setattr(a, "_smart_verdict", forbidden)
    return a, seen


@requires_p1
def test_mandatory_gate_ignores_yolo_off_and_remembered_grants(human):
    a, seen = human
    for _ in range(2):
        assert a.request_tool_approval("write_file", "owner rule", approval_policy="mandatory",
                                       effective_args={"path": "/tmp/example"})["approved"]
    assert len(seen) == 2
    assert all(not item[2]["allow_session"] and not item[2]["allow_permanent"] for item in seen)


@requires_p1
@pytest.mark.parametrize("choice", ["deny", "timeout", "cancelled", "always", "session", None, "invalid"])
def test_only_a_fresh_once_answer_can_grant(human, monkeypatch, choice):
    a, _seen = human
    monkeypatch.setattr(a, "prompt_dangerous_approval", lambda *args, **kwargs: choice)
    assert not a.request_tool_approval("terminal", "owner rule", approval_policy="mandatory")["approved"]


@requires_p1
def test_no_human_never_becomes_cron_autoapproval(human, monkeypatch):
    a, seen = human
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")
    monkeypatch.setattr(a, "_presence", lambda cb=None: (None, False, False, False))
    result = a.request_tool_approval("terminal", "owner rule", approval_policy="mandatory")
    assert not result["approved"] and not seen


@requires_p1
@pytest.mark.parametrize("decision", [
    {"choice": "once", "resolved": True},
    {"choice": None, "resolved": False},
    {"choice": "deny", "resolved": True},
    {"choice": "always", "resolved": True},
    {"choice": None, "resolved": False, "cancelled": "turn-ended"},
    {"choice": None, "resolved": False, "notify_failed": True},
])
def test_native_gateway_payload_and_failure_modes(human, monkeypatch, decision):
    a, _seen = human
    sent = []
    monkeypatch.setattr(a, "_presence", lambda cb=None: (None, False, True, False))
    monkeypatch.setattr(a, "_gateway_notify_cb", lambda key: lambda data: None)

    def answer(session, callback, data, **kwargs):
        sent.append(data)
        return decision

    monkeypatch.setattr(a, "_await_gateway_decision", answer)
    result = a.request_tool_approval("patch", "owner rule", approval_policy="mandatory")
    assert result["approved"] is (decision.get("choice") == "once" and decision["resolved"])
    assert len(sent) == 1 and sent[0]["allow_permanent"] is False and sent[0]["allow_session"] is False


@requires_p1
def test_selected_native_transport_is_used_once_only(human, monkeypatch):
    a, seen = human
    sent = []

    def present(**payload):
        sent.append(payload)
        return {"selected": True, "choice": "once"}

    monkeypatch.setattr(a, "_present_with_selected_transport", present)
    assert a.request_tool_approval("patch", "rule", approval_policy="mandatory")["approved"]
    assert len(sent) == 1 and not seen
    assert sent[0]["allow_session"] is False and sent[0]["allow_permanent"] is False


@requires_p1
def test_transport_failure_and_missing_gateway_delivery_stop(human, monkeypatch):
    a, seen = human
    monkeypatch.setattr(a, "_present_with_selected_transport", lambda **kw: {
        "selected": True, "failure": "unavailable", "fallback": "deny"})
    assert not a.request_tool_approval("patch", "rule", approval_policy="mandatory")["approved"]
    assert not seen
    monkeypatch.setattr(a, "_present_with_selected_transport", lambda **kw: {"selected": False})
    monkeypatch.setattr(a, "_presence", lambda cb=None: (None, False, True, False))
    monkeypatch.setattr(a, "_gateway_notify_cb", lambda key: None)
    assert not a.request_tool_approval("patch", "rule", approval_policy="mandatory")["approved"]


@requires_p1
def test_directive_priority_and_effective_argument_snapshot(hermes_gate, human):
    from hermes_cli.plugins import PluginContext, PluginManifest

    a, seen = human
    manager = hermes_gate[1]
    ctx = PluginContext(PluginManifest(name="p1-probe"), manager)
    ctx.register_hook("pre_tool_call", lambda **kw: {"action": "approve", "message": "ordinary"})
    ctx.register_hook("pre_tool_call", lambda **kw: {"action": "approve", "message": "mandatory", "approval_policy": "mandatory"})
    ctx.register_hook("pre_tool_call", lambda **kw: {"action": "modify", "args": {"content": "effective content"}})
    original = {"path": "/tmp/example", "content": "old"}
    message, effective = plugins._dispatch_pre_tool_call_hooks("write_file", original)
    assert message is None and effective["content"] == "effective content"
    assert json.loads(seen[0][0])["args"] == effective
    original["content"] = "changed while human was answering"
    assert effective["content"] == "effective content"


@requires_p1
def test_a_veto_still_wins_over_mandatory_approval(hermes_gate, human):
    from hermes_cli.plugins import PluginContext, PluginManifest

    manager = hermes_gate[1]
    ctx = PluginContext(PluginManifest(name="p1-veto-probe"), manager)
    ctx.register_hook("pre_tool_call", lambda **kw: {"action": "approve", "approval_policy": "mandatory"})
    ctx.register_hook("pre_tool_call", lambda **kw: {"action": "block", "message": "veto"})
    assert plugins.resolve_pre_tool_block("terminal", {"command": "pwd"}) == "veto"
    assert not human[1]


@requires_p1
def test_prompt_redaction_is_forced_even_when_generic_redaction_is_disabled(human, monkeypatch):
    from agent import redact

    a, seen = human
    calls = []

    def sanitize(text, *, force=False, **kwargs):
        calls.append(force)
        return text.replace("PRIVATE_SCREEN_MARKER", "[REDACTED]") if force else text

    monkeypatch.setattr(redact, "redact_sensitive_text", sanitize)
    assert a.request_tool_approval("patch", "PRIVATE_SCREEN_MARKER", approval_policy="mandatory",
                                   effective_args={"content": "PRIVATE_SCREEN_MARKER"})["approved"]
    assert calls and all(calls)
    assert "PRIVATE_SCREEN_MARKER" not in seen[0][0] + seen[0][1]
