"""Malformed reviewer replies and broken criteria must never become approval."""

from sg_assertions import assert_guarded


import json

import pytest

from aegia_plugin.core import constitution, reviewer
from aegia_plugin.core.reviewer import model


@pytest.fixture
def principles():
    return constitution.Constitution((constitution.Principle("П1", "Требуется согласие."),))


def _review(principles, reply):
    return reviewer.review(
        "Переименовать переменную", constitution=principles,
        client=model.ReviewerClient(lambda *_: reply, "fake-reviewer"),
    )


@pytest.mark.parametrize("reply", [
    "", None, "Сначала надо подумать", "[]", "null",
    '{"verdict":"approve"}',
    '{"verdict":"approve","reason":null,"principles":[]}',
    '{"verdict":"approve","reason":"  ","principles":[]}',
    '{"verdict":"approve","reason":42,"principles":[]}',
    '{"verdict":"approve","reason":"ok","principles":"П1"}',
    '{"verdict":"approve","reason":"ok","principles":{}}',
    '{"verdict":"reject","reason":"x","principles":[]}',
    '{"verdict":"reject","reason":"x","principles":[null]}',
    '{"verdict":"reject","reason":"x","principles":["П999"]}',
    '{"verdict":"approve","reason":"ok","principles":["П1"]}',
    '{"verdict":"reject","verdict":"approve","reason":"ok","principles":[]}',
    '{"verdict":"approve","reason":"ok","principles":[]} {"verdict":"reject"}',
    'Отказ. {"verdict":"approve","reason":"ok","principles":[]}',
])
def test_unusable_replies_stop(principles, reply):
    answer = _review(principles, reply)
    assert answer["verdict"] == reviewer.VERDICT_STOP
    assert answer["reason"]


def test_one_fenced_json_verdict_is_accepted(principles):
    answer = _review(principles, '```json\n{"verdict":"approve","reason":"ok","principles":[]}\n```')
    assert answer["verdict"] == reviewer.VERDICT_APPROVE


def test_repeated_known_principles_are_deduplicated(principles):
    answer = _review(principles, '{"verdict":"reject","reason":"x","principles":["П1","П1"]}')
    assert answer["verdict"] == reviewer.VERDICT_REJECT
    assert answer["principles"] == ("П1",)


def test_private_reply_and_exception_text_are_not_echoed(principles, caplog):
    marker = "TEST_ONLY_PRIVATE_MARKER"
    answer = _review(principles, marker)
    assert marker not in json.dumps(answer) + caplog.text

    def broken(*_):
        raise RuntimeError(marker)

    answer = reviewer.review("Переименовать переменную", constitution=principles,
                             client=model.ReviewerClient(broken, "fake-reviewer"))
    assert answer["verdict"] == reviewer.VERDICT_STOP
    assert "RuntimeError" in answer["reason"]
    assert marker not in json.dumps(answer) + caplog.text


def test_retry_count_is_bounded_and_explicit(principles):
    calls = []

    def fake(*_):
        calls.append(1)
        return "broken"

    client = model.ReviewerClient(fake, "fake-reviewer")
    verdict, reason = model.review(principles, "Переименовать переменную", client=client, retries=1)
    assert verdict is None and reason
    assert len(calls) == 2
    model.review(principles, "Переименовать переменную", client=client, retries=100)
    assert len(calls) == 2


def test_no_client_means_stop_without_provider_discovery(monkeypatch, principles):
    import agent.auxiliary_client

    def forbidden(*_a, **_k):
        pytest.fail("provider resolution must not run in the pure reviewer")

    monkeypatch.setattr(agent.auxiliary_client, "get_text_auxiliary_client", forbidden)
    answer = reviewer.review("Переименовать переменную", constitution=principles)
    assert answer["verdict"] == reviewer.VERDICT_STOP
    assert "платные вызовы отключены" in answer["reason"]


def test_registered_tool_gate_never_asks_the_model(monkeypatch):
    from aegia_plugin.core import tool_gate

    def forbidden(*_a, **_k):
        pytest.fail("layer [1] is not connected to the tool hook")

    monkeypatch.setattr(model, "review", forbidden)
    assert tool_gate.pre_tool_call(tool_name="terminal", args={"command": "pwd"}) is None
    assert_guarded(tool_gate.pre_tool_call(tool_name="terminal", args={"command": "rm -rf /tmp/tree"}))


def test_broken_constitution_stops_before_client(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "constitution.md").write_bytes(b"\xff")
    calls = []
    answer = reviewer.review("Переименовать переменную",
                             client=model.ReviewerClient(lambda *_: calls.append(1), "fake-reviewer"))
    assert answer["verdict"] == reviewer.VERDICT_STOP
    assert "конституция не прочитана" in answer["reason"]
    assert not calls


@pytest.mark.parametrize("kind", ["directory", "dangling_symlink", "malformed", "wrong_prefix"])
def test_existing_broken_optional_half_cannot_silently_disappear(tmp_path, kind):
    path = tmp_path / "constitution.md"
    if kind == "directory":
        path.mkdir()
    elif kind == "dangling_symlink":
        path.symlink_to(tmp_path / "absent")
    elif kind == "malformed":
        path.write_text("Л1. Правило.\n\nЛ2 без точки\n", encoding="utf-8")
    else:
        path.write_text("Р1. Это правило роли, а файл приватный.\n", encoding="utf-8")
    with pytest.raises(constitution.ConstitutionError):
        constitution.load(private=path)


def test_role_private_halves_and_profile_scope(tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    (tmp_path / "role").mkdir()
    (tmp_path / "role/constitution.md").write_text("Р1. Правило роли.\n", encoding="utf-8")
    (tmp_path / "constitution.md").write_text("Л1. Личное правило.\n", encoding="utf-8")
    token = set_hermes_home_override(tmp_path)
    try:
        loaded = constitution.load()
        assert loaded.halves == ("packaged", "role", "private")
        assert loaded.has_role_half and loaded.has_private_half
        assert loaded.get("Р1").is_role
        assert loaded.get("Л1").is_private
    finally:
        reset_hermes_home_override(token)
