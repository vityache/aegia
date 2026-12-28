"""Route proposals obey explicit choices, preserve uncertainty and never execute work."""

import argparse
import io
import json
from pathlib import Path

import pytest

from aegia_plugin import cli
from aegia_plugin.core import router
from aegia_plugin.core.router import explicit, registry, signals


@pytest.fixture
def public():
    return registry.load(private=False, role=False)


def write_profile(text, *, role=False):
    path = registry.role_routes_path() if role else registry.private_routes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("text", ["Стоп, сделай через codex", "Отмена, напиши текст опусом", "стой"])
def test_stop_precedes_named_route_and_even_broken_registry(monkeypatch, text):
    monkeypatch.setattr(router, "load", lambda: pytest.fail("stop must not read the registry"))
    result = router.classify(text)
    assert result["bypass"] and result["bypass_kind"] == "stop"
    assert not result["resolved"] and not result["ready_to_execute"]


@pytest.mark.parametrize("text,model,executor", [
    ("сделай через клода", "sonnet", "claude_code"),
    ("напиши текст опусом", "opus", "internal"),
    ("сделай фэйблом", "fable", "claude_code"),
    ("через кодекс почини тесты", None, "codex"),
    ("почини код через aider", "deepseek-code", "aider"),
])
def test_named_choices_are_preserved_but_execution_is_not_claimed(public, text, model, executor):
    result = router.classify(text, registry=public)
    assert result["model"] == model and result["executor"] == executor
    assert result["resolved"] and not result["ready_to_execute"]


@pytest.mark.parametrize("text", [
    "почему opus такой дорогой", "сколько стоит sonnet", "сравни codex и aider",
    "что умеет джемини", "кодексом предусмотрено", "что там с qwen?",
    "не используй opus", "не делай через codex", "без aider",
])
def test_mentions_and_simple_negations_are_not_explicit_requests(text):
    choice = explicit.detect(text)
    assert not choice


def test_full_alias_wins_over_a_shorter_family_name(public):
    result = router.classify("напиши текст через opus-local", registry=public,
                             aliases={"opus": "direct", "opus-local": "local"})
    assert result["model"] == "opus-local" and result["backend"] == "local"


def test_explicit_model_cannot_inherit_an_unrelated_backend(public):
    result = router.classify("напиши текст через qwen", registry=public)
    assert result["model"] == "qwen" and result["backend"] is None
    result = router.classify("напиши текст через qwen", registry=public, aliases={"qwen": "local"})
    assert result["backend"] == "local"
    result = router.classify("вызови opus в claude code", registry=public, aliases={"opus": "direct"})
    assert result["backend"] == "subscription"


def test_custom_model_from_registry_can_be_named():
    write_profile("routes: {domains: {text: {standard: {executor: internal, model: example-alias, backend: local}}}}")
    result = router.classify("перепиши через example-alias")
    assert result["model"] == "example-alias" and result["backend"] == "local"


def test_unknown_work_abstains_instead_of_claiming_default(public):
    result = router.classify("сделай как-нибудь получше", registry=public)
    assert result["domain"] is None and result["ask_user"] and not result["resolved"]
    assert "классификатор не подключён" in result["reason"]


@pytest.mark.parametrize("text", ["", "ок", "да"])
def test_image_metadata_is_not_lost_as_an_acknowledgement(public, text):
    result = router.classify(text, registry=public, attachments=("image",), pending_question=True)
    assert result["domain"] == "vision" and not result["bypass"]
    assert result["substance"] == "attachment"


def test_attachment_and_url_hints_do_not_overrule_a_task(public):
    result = router.classify("Почини баг в файле example.py на скриншоте", registry=public, attachments=("image",))
    assert result["domain"] == "coding.project"
    result = router.classify("Сократи текст, вот ссылка https://example.test/", registry=public)
    assert result["domain"] == "text"
    assert router.classify("https://example.test/", registry=public)["domain"] == "computer.browser"


def test_pending_answer_and_waiting_do_not_start_work(public):
    result = router.classify("вариант номер два", registry=public, pending_question=True)
    assert result["bypass_kind"] == "answer"
    result = router.classify("Пока просто прими файлы и жди описания", registry=public)
    assert result["await_instruction"] and not result["ask_user"]


def test_await_review_and_confirmation_are_metadata(public):
    mail = router.classify("Отправь письмо на почту", registry=public)
    assert mail["domain"] == "email.write" and mail["review"] and mail["confirm"]
    production = router.classify("Поправь конфиг и выложи на прод", registry=public)
    assert production["review"]
    assert not router.classify("Поправь конфиг", registry=public)["review"]
    assert router.classify("Найди в интернете источники", registry=public)["substance"] == "sources"


def test_project_topic_and_name_are_profile_owned():
    write_profile("routes:\n  projects:\n    - {name: ExampleProject, aliases: [примерпроекта], topic: 7, path: /srv/example}\n")
    for text, kwargs in (("посчитай статистику", {"topic": 7}), ("поработай с ExampleProject", {}),
                         ("поработай с примерпроекта", {}), ("поработай с /srv/example/src", {})):
        result = router.classify(text, **kwargs)
        assert result["domain"] == "coding.project"
    reg = registry.load()
    assert not signals.matched_projects("/srv/example-other", topic=None, registry=reg)
    assert not signals.matched_projects("/prefix/srv/example/src", topic=None, registry=reg)


def test_ignored_project_is_not_matched():
    write_profile("routes: {projects: [{name: ExampleProject, topic: 7, ignored: true}]}")
    result = router.classify("ExampleProject", topic=7)
    assert not result["resolved"]


def test_project_named_like_acknowledgement_is_still_a_task():
    write_profile("routes: {projects: [{name: Тест}]}")
    result = router.classify("Тест")
    assert not result["bypass"] and result["domain"] == "coding.project"


def test_overlay_order_and_atomic_standard_pairing():
    write_profile("routes: {domains: {presentation: {label: role-label, artifact: {dir: /srv/artifacts}}}}", role=True)
    path = write_profile("routes: {domains: {presentation: {label: private-label, standard: {executor: internal, model: custom}}}}")
    reg = registry.load()
    domain = reg.domain("presentation")
    assert reg.halves == ("packaged", "role", "private")
    assert domain.label == "private-label" and domain.model == "custom" and domain.backend is None
    assert domain.artifact.format == "pptx" and domain.artifact.directory == "/srv/artifacts"
    path.write_text("routes: {domains: {presentation: {label: changed}}}")
    assert registry.load().domain("presentation").label == "changed"


def test_invalid_role_half_is_not_hidden_by_private_override():
    write_profile("routes: {domains: {text: {review: invalid}}}", role=True)
    write_profile("routes: {domains: {text: {review: never}}}")
    with pytest.raises(registry.RegistryError):
        registry.load()


@pytest.mark.parametrize("body", [
    "", "[]", "routes: null", "routes: {}\nother: {}", "routes: {version: true}",
    "routes: {version: 2}", "routes: {unknown: value}", "routes: {default_domain: missing}",
    "routes: {domains: {text: null}}", "routes: {domains: {text: {standard: {model: custom}}}}",
    "routes: {domains: {text: {standard: {executor: unknown}}}}",
    "routes: {domains: {text: {routeless: 'false'}}}",
    "routes: {domains: {text: {substance: other}}}",
    "routes: {domains: {text: {review: never, review: always}}}",
    "routes: {domains: {text: {signals: [{words: [xx]}]}}}",
    "routes: {domains: {text: {signals: [{pattern: '[bad'}]}}}",
    "routes: {domains: {text: {signals: [{words: [example], weight: true}]}}}",
    "routes: {domains: {text: {artifact: {format: '../exe'}}}}",
    "routes: {projects: [{name: example, topic: true}]}",
    "routes: {projects: [{name: example, domain: absent}]}",
    "routes: {projects: [{name: example}, {name: EXAMPLE}]}",
])
def test_broken_route_data_never_silently_defaults(body):
    write_profile(body)
    with pytest.raises(registry.RegistryError):
        router.classify("напиши текст")


@pytest.mark.parametrize("kind", ["directory", "dangling", "encoding"])
def test_existing_broken_optional_half_cannot_disappear(kind):
    path = registry.private_routes_path()
    if kind == "directory":
        path.mkdir()
    elif kind == "dangling":
        path.symlink_to(path.parent / "absent")
    else:
        path.write_bytes(b"\xff")
    with pytest.raises(registry.RegistryError):
        registry.load()


def test_profile_context_precedes_environment(tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    token = set_hermes_home_override(tmp_path)
    try:
        write_profile("routes: {domains: {text: {label: profile-label}}}")
        assert registry.load().domain("text").label == "profile-label"
    finally:
        reset_hermes_home_override(token)
    assert registry.load().domain("text").label != "profile-label"


def test_custom_signals_are_applied_without_becoming_packaged_data():
    write_profile("""routes:
  domains:
    custom:
      standard: {executor: internal, model: example-model, backend: local}
      signals: [{words: [примерсигнала]}]
""")
    result = router.classify("Обработай примерсигнала")
    assert result["domain"] == "custom" and result["model"] == "example-model"


def test_equal_signals_abstain_without_choosing_by_dictionary_order():
    write_profile("""routes:
  domains:
    first:
      standard: {executor: internal}
      signals: [{words: [примерсигнала]}]
    second:
      standard: {executor: internal}
      signals: [{words: [примерсигнала]}]
""")
    result = router.classify("примерсигнала")
    assert not result["resolved"] and result["ask_user"]


@pytest.mark.parametrize("options", [
    {"topic": True}, {"topic": -1}, {"attachments": "image"}, {"attachments": [42]},
    {"pending_question": "false"}, {"aliases": []}, {"aliases": {"example": []}},
    {"aliases": {"EXAMPLE": "local", "example": "direct"}},
])
def test_malformed_routing_context_is_rejected(public, options):
    with pytest.raises(ValueError):
        router.classify("напиши текст", registry=public, **options)


def test_router_does_not_resolve_providers_execute_tools_or_write_state(public, monkeypatch):
    from agent import auxiliary_client
    from aegia_plugin.core import spend
    import model_tools

    def forbidden(*_a, **_kw):
        pytest.fail("routing proposals must stay read-only and free")

    monkeypatch.setattr(auxiliary_client, "get_text_auxiliary_client", forbidden)
    monkeypatch.setattr(model_tools, "handle_function_call", forbidden)
    monkeypatch.setattr(spend, "record", forbidden)
    for text in ("ок", "сделай через codex", "нераспознаваемое бормотание"):
        first = router.classify(text, registry=public)
        assert first == router.classify(text, registry=public)
        assert first["method"] and first["reason"] and not first["ready_to_execute"]


def test_route_cli_reads_stdin_and_reports_proposal_without_writing(monkeypatch, capsys):
    parser = argparse.ArgumentParser()
    cli.setup(parser)
    monkeypatch.setattr("sys.stdin", io.StringIO("Сделай презентацию из трёх слайдов"))
    before = set(registry.home().rglob("*"))
    assert cli.run(parser.parse_args(["route"])) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["domain"] == "presentation" and not result["ready_to_execute"]
    assert before == set(registry.home().rglob("*"))


def test_route_cli_distinguishes_unresolved_and_input_errors(capsys):
    parser = argparse.ArgumentParser()
    cli.setup(parser)
    assert cli.run(parser.parse_args(["route", "непонятное бормотание"])) == 1
    capsys.readouterr()
    write_profile("routes: {domains: TEST_ONLY_PRIVATE_MARKER}")
    assert cli.run(parser.parse_args(["route", "напиши текст"])) == 2
    assert "TEST_ONLY_PRIVATE_MARKER" not in capsys.readouterr().out
