"""Route hints reach Hermes' real turn context; chat inspection never calls a model."""

from sg_assertions import assert_guarded


import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aegia_plugin import commands
from aegia_plugin.core import router
from aegia_plugin.core.router import hooks


def enable():
    hooks.settings_path().write_text("routing: {enabled: true}", encoding="utf-8")


def test_missing_and_packaged_routing_settings_are_off_without_writes(monkeypatch):
    def forbidden(*_a, **_kw):
        pytest.fail("disabled routing must not even classify")

    monkeypatch.setattr(hooks, "classify", forbidden)
    assert not hooks.enabled()
    assert hooks.pre_llm_call(user_message="Напиши текст") is None
    assert not hooks.settings_path().exists()
    sample = Path(hooks.__file__).parents[1] / "templates/routing.yaml"
    assert "enabled: false" in sample.read_text()


def test_explicitly_disabled_settings_do_not_read_routes(monkeypatch):
    hooks.settings_path().write_text("routing: {enabled: false}")
    monkeypatch.setattr(hooks, "classify", lambda *_: pytest.fail("disabled routing"))
    assert hooks.pre_llm_call(user_message="Напиши текст") is None


@pytest.mark.parametrize("text", [
    "", "[]", "routing: null", "routing: {}", "routing: {enabled: 'false'}",
    "routing: {enabled: 1}", "routing: {enabled: true, enabled: false}",
    "routing: {enabled: true, unknown: value}", "other: {enabled: true}",
])
def test_malformed_routing_configuration_is_explicitly_unavailable(text):
    hooks.settings_path().write_text(text, encoding="utf-8")
    with pytest.raises(hooks.RoutingSettingsError):
        hooks.enabled()
    assert hooks.pre_llm_call(user_message="Напиши текст") == {"context": hooks.UNAVAILABLE}


@pytest.mark.parametrize("kind", ["directory", "dangling", "encoding"])
def test_existing_broken_routing_configuration_cannot_disappear(kind):
    path = hooks.settings_path()
    if kind == "directory":
        path.mkdir()
    elif kind == "dangling":
        path.symlink_to(path.parent / "absent")
    else:
        path.write_bytes(b"\xff")
    assert hooks.pre_llm_call(user_message="Напиши текст") == {"context": hooks.UNAVAILABLE}


@pytest.mark.parametrize("text", ["ок", "Продолжай", "Стоп, сделай через codex"])
def test_conversational_bypass_does_not_inject_extra_context(text):
    enable()
    assert hooks.pre_llm_call(user_message=text) is None


def test_child_tasks_and_nontext_turns_are_not_rerouted(monkeypatch):
    monkeypatch.setattr(hooks, "enabled", lambda: pytest.fail("skip before profile reads"))
    assert hooks.pre_llm_call(user_message="почини код", parent_session_id="parent") is None
    assert hooks.pre_llm_call(user_message=[{"type": "text", "text": "почини код"}]) is None
    assert hooks.pre_llm_call(user_message=None) is None


def test_hint_uses_derived_fields_and_discloses_execution_and_metadata_limits():
    enable()
    marker = "TEST_ONLY_PRIVATE_MARKER"
    note = hooks.pre_llm_call(user_message=f"Напиши текст {marker}", future_field="compatible")["context"]
    assert '"domain": "text"' in note and '"ready_to_execute": false' in note
    assert "не запускались" in note and "Метаданные топика и вложений" in note
    assert marker not in note
    assert "а не разрешение на действие" in note


def test_private_project_signals_and_paths_are_not_added_to_prompt(caplog):
    enable()
    marker = "TEST_ONLY_PRIVATE_MARKER"
    (hooks.settings_path().parent / "routes.yaml").write_text(
        f"routes: {{projects: [{{name: {marker}, path: /srv/example}}]}}", encoding="utf-8")
    note = hooks.pre_llm_call(user_message=f"Поработай с {marker}")["context"]
    assert '"domain": "coding.project"' in note
    assert marker not in note + caplog.text and "/srv/example" not in note


def test_broken_routes_are_reported_without_echoing_private_source(caplog):
    enable()
    (hooks.settings_path().parent / "routes.yaml").write_text("routes: {domains: TEST_ONLY_PRIVATE_MARKER}")
    assert hooks.pre_llm_call(user_message="Напиши текст") == {"context": hooks.UNAVAILABLE}
    assert "TEST_ONLY_PRIVATE_MARKER" not in caplog.text


def test_unexpected_hook_errors_stay_fail_open_without_private_logs(monkeypatch, caplog):
    enable()

    def broken(*_a, **_kw):
        raise RuntimeError("TEST_ONLY_PRIVATE_MARKER")

    monkeypatch.setattr(hooks, "classify", broken)
    with caplog.at_level("DEBUG", logger="aegia"):
        assert hooks.pre_llm_call(user_message="Напиши текст") is None
    assert "RuntimeError" in caplog.text and "TEST_ONLY_PRIVATE_MARKER" not in caplog.text


def test_oversized_derived_metadata_gets_a_small_notice():
    result = router.classify("Напиши текст")
    result["model"] = "TEST_ONLY_PRIVATE_MARKER" * 200
    assert hooks.context_note(result) == hooks.TOO_LARGE
    assert len(hooks.TOO_LARGE) < hooks.MAX_HINT_CHARS


def test_profile_context_is_observed_on_every_turn(tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    enable()
    assert hooks.pre_llm_call(user_message="Напиши текст")
    token = set_hermes_home_override(tmp_path)
    try:
        assert hooks.pre_llm_call(user_message="Напиши текст") is None
        enable()
        assert hooks.pre_llm_call(user_message="Напиши текст")
        hooks.settings_path().write_text("routing: {enabled: false}")
        assert hooks.pre_llm_call(user_message="Напиши текст") is None
    finally:
        reset_hermes_home_override(token)
    assert hooks.pre_llm_call(user_message="Напиши текст")


@pytest.fixture
def registered(plugin, monkeypatch):
    from hermes_cli import plugins
    from hermes_cli.plugins_manifest import parse_manifest_file

    root = Path(__file__).resolve().parents[1]
    manifest = parse_manifest_file(root / "plugin.yaml", root, "test", "")
    manager = plugins.PluginManager()
    manager._discovered = True
    plugin.register(plugins.PluginContext(manifest, manager))
    monkeypatch.setattr(plugins, "get_plugin_manager", lambda: manager)
    yield plugins, manager
    manager.unload()


def test_real_turn_collector_receives_hint_without_mutating_user_history(registered, monkeypatch):
    from agent.turn_context import _collect_pre_llm_call_context, compose_user_api_content
    from agent import hook_output_spill

    enable()
    # Isolate the host's unrelated config-loader work. Keep its real spill
    # implementation and ordinary cap so an oversized output would write.
    monkeypatch.setattr(hook_output_spill, "get_spill_config", lambda: {"enabled": True, "max_chars": 10000})
    agent = SimpleNamespace(session_id="test-session", model="fake-model", platform="cli")
    messages = [{"role": "user", "content": "Напиши текст"}]
    original = copy.deepcopy(messages)
    note = _collect_pre_llm_call_context(agent, effective_task_id="task", turn_id="turn",
        original_user_message=messages[0]["content"], messages=messages, conversation_history=[])
    assert '"domain": "text"' in note
    assert compose_user_api_content(messages[0]["content"], "", note).endswith(note)
    assert messages == original and agent.model == "fake-model"
    # Hermes lifecycle may initialize its own profile directories. The hint
    # must not spill or create an Aegia journal in that host-owned setup.
    assert not (hooks.settings_path().parent / "hook_outputs").exists()
    assert not (hooks.settings_path().parent / "plugin-data/aegia").exists()


def test_removing_registered_hook_removes_the_hint(registered):
    plugins, manager = registered
    enable()
    assert plugins.invoke_hook("pre_llm_call", user_message="Напиши текст")[0]["context"]
    manager._hooks["pre_llm_call"].clear()
    assert plugins.invoke_hook("pre_llm_call", user_message="Напиши текст") == []


@pytest.mark.parametrize("text", [None, "status", "route", "unknown example"])
def test_chat_command_usage_does_not_run_a_model(text):
    assert commands.run(text) == commands.USAGE


def test_registered_chat_command_uses_native_dispatch_and_topic(registered):
    from hermes_cli.plugin_command_dispatch import invoke_plugin_command

    plugins, _manager = registered
    (hooks.settings_path().parent / "routes.yaml").write_text(
        "routes: {projects: [{name: ExampleProject, topic: 7}]}")
    handler = plugins.get_plugin_command_handler("aegia")
    reply = invoke_plugin_command(handler, "route\nпосчитай статистику", source=SimpleNamespace(thread_id="7"),
                                  session_id="test", platform="telegram")
    result = json.loads(reply.split("\n", 1)[1])
    assert result["domain"] == "coding.project" and not result["ready_to_execute"]
    assert not hooks.enabled()  # Explicit inspection does not require automatic hints.


@pytest.mark.parametrize("topic", [True, "not-a-topic", -1])
def test_invalid_source_topic_is_not_guessed(topic):
    assert "топик сообщения не распознан" in commands.run("route Напиши текст", source=SimpleNamespace(thread_id=topic))


def test_command_errors_do_not_leak_private_text(monkeypatch, caplog):
    def broken(*_a, **_kw):
        raise RuntimeError("TEST_ONLY_PRIVATE_MARKER")

    monkeypatch.setattr(router, "classify", broken)
    assert commands.run("route example") == commands.UNAVAILABLE
    assert "RuntimeError" in caplog.text and "TEST_ONLY_PRIVATE_MARKER" not in caplog.text


def test_routing_settings_remain_protected_by_tool_gate():
    from aegia_plugin.core import tool_gate

    result = tool_gate.pre_tool_call(tool_name="write_file", args={"path": str(hooks.settings_path()), "content": "example"})
    assert_guarded(result) and "П7" in result["message"]


def test_integration_never_resolves_clients_executes_tools_or_records_spend(monkeypatch):
    from agent import auxiliary_client
    from aegia_plugin.core import spend
    import model_tools

    def forbidden(*_a, **_kw):
        pytest.fail("route integration must not execute or charge")

    enable()
    monkeypatch.setattr(auxiliary_client, "get_text_auxiliary_client", forbidden)
    monkeypatch.setattr(model_tools, "handle_function_call", forbidden)
    monkeypatch.setattr(spend, "record", forbidden)
    before = set(hooks.settings_path().parent.rglob("*"))
    assert hooks.pre_llm_call(user_message="Напиши текст")
    assert '"domain": "text"' in commands.run("route Напиши текст")
    assert set(hooks.settings_path().parent.rglob("*")) == before
