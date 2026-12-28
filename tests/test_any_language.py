"""Aegia understands the owner in any language: typed answers, commands, wishes about pictures, view counts."""

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from aegia_plugin import commands
from aegia_plugin.core import (language, meaning, owner_button, pilot, pilot_agent_tools as tools, pilot_bindings, pilot_media as media,
                               video_views, words)
from aegia_plugin.core.reviewer import runtime
from test_words import speak


def test_a_word_of_consent_is_never_a_refusal_elsewhere():
    assert not words.SPOKEN["yes"] & words.SPOKEN["no"] and not words.SPOKEN["day"] & words.SPOKEN["month"]
    for name, spoken in words.SPOKEN.items():
        assert all(words.means(name, word.capitalize() + ".") for word in spoken), name


@pytest.fixture
def card():
    """A real Hermes card on a real loop; the owner's typed words go through the plugin's own hook."""
    from approval import clarify_gateway

    loop, shown = asyncio.new_event_loop(), threading.Event()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    async def send_clarify(**_kwargs):
        shown.set()
        return SimpleNamespace(success=True)

    def ask(text, forwarded=False):
        answers = []
        ingress = SimpleNamespace(loop=loop, adapter=SimpleNamespace(send_clarify=send_clarify))
        asking = threading.Thread(target=lambda: answers.append(
            owner_button.confirm(ingress, "session", "1", "Удалить папку?", "Выполнить один раз", "Не выполнять")))
        asking.start()
        assert shown.wait(5)
        shown.clear()
        event = SimpleNamespace(text=text, source=None, raw_message=SimpleNamespace(forward_origin=forwarded or None))
        directive = pilot.typed_answer(event, SimpleNamespace(_session_key_for_source=lambda _source: "session"))
        card = clarify_gateway.get_pending_for_session("session", include_choice_prompts=True)
        outcome = clarify_gateway.attempt_text_response(card.clarify_id, directive["text"] if directive else text)
        if outcome != clarify_gateway.TEXT_RESOLVED:
            clarify_gateway.resolve_gateway_clarify(card.clarify_id, clarify_gateway.CANCELLED)
        asking.join(5)
        return answers[0]

    yield ask
    loop.call_soon_threadsafe(loop.stop)
    assert not owner_button._open


@pytest.mark.parametrize("text, answer", [
    ("да", True), ("Sí!", True), ("oui", True), ("はい。", True), ("1", True), ("нет", False), ("Nein.", False), ("no", False),
    ("Sí, pero mejor muévela", None), ("tak se to nedělá", None), ("так", None)])
def test_a_typed_answer_works_like_the_button(card, text, answer):
    assert card(text) is answer


def test_a_forwarded_yes_is_not_the_owners(card):
    assert card("sí", forwarded=True) is None


@pytest.mark.parametrize("text, period", [("", "day"), ("mes", "month"), ("Mês", "month"), ("今日", "day"), ("месяц", "month"),
                                          ("semana", None)])
def test_spend_takes_the_period_in_any_language(monkeypatch, speak, text, period):
    from aegia_plugin.core import spend

    speak("ru")
    monkeypatch.setattr(spend, "report", lambda name: name)
    monkeypatch.setattr(commands, "calendar_status", lambda: "")
    reply = commands.spend(text)
    assert reply == period if period else "/spend день" in reply and "/spend месяц" in reply


@pytest.mark.parametrize("text", ["область 10 20 200 60", "zona 10, 20, 200, 60 por favor", "x1=10 y1=20 x2=200 y2=60",
                                  "范围10 20 200 60的文字", "Bereich 10px 20px 200px 60px"])
def test_coordinates_count_only_when_the_owner_wrote_them(text):
    assert media.names_box(text, [10, 20, 200, 60])
    assert not media.names_box(text, [10, 20, 200, 61]) and not media.names_box("640x360, 10 20", [10, 20, 200, 60])


@pytest.mark.parametrize("text", ["«OPEN»", "“OPEN”", "„OPEN“", "»OPEN«", '"OPEN"', "「OPEN」", "‹OPEN›", "”OPEN”"])
def test_quoted_words_are_recognised_in_any_marks(text):
    assert [match[1] for match in media.QUOTED.finditer(f"a {text} b {text}")] == ["OPEN", "OPEN"]


def test_a_reference_in_latin_letters_is_the_same_text():
    assert tools.resolve_literal("FRAGMENT_1", {"ФРАГМЕНТ_1": "OPEN"}) == "OPEN" == tools.resolve_literal("“ФРАГМЕНТ_1”", {"ФРАГМЕНТ_1": "OPEN"})


@pytest.fixture
def reader(monkeypatch):
    state = SimpleNamespace(answer="none", asked=[])

    def complete(_config, _seconds, messages, *, think):
        assert think is False
        state.asked.append(messages[1]["content"])
        if state.answer is None:
            raise TimeoutError
        return SimpleNamespace(content=json.dumps({"forbids": state.answer}))

    monkeypatch.setattr(runtime, "settings", lambda: SimpleNamespace(enabled=True))
    monkeypatch.setattr(runtime, "complete", complete)
    state.access = lambda text: tools.Access(SimpleNamespace(text=text))
    return state


@pytest.mark.parametrize("answer, forbidden", [("cloud", {"cloud"}), ("both", {"cloud", "local"}), ("none", set()), ("maybe", set()),
                                               (None, set())])
def test_a_ban_is_read_once_and_without_quoted_text(reader, answer, forbidden):
    reader.answer, access = answer, reader.access("solo en mi ordenador: “secreto”")
    assert meaning.forbidden(access) == forbidden == meaning.forbidden(access)
    assert len(reader.asked) == 1 and "secreto" not in reader.asked[0]


def test_a_banned_picture_never_reaches_the_card(reader, monkeypatch):
    from aegia_plugin.core import pictures

    reader.answer = "cloud"
    monkeypatch.setattr(owner_button, "confirm", lambda *_a: pytest.fail("card"))
    ingress = SimpleNamespace(text="solo en mi ordenador", forwarded=False, sources={"attachment": object()}, unavailable=None, literals={})
    result = pictures.redraw(SimpleNamespace(result=lambda *row: row), {"source": "attachment", "instruction": "fondo azul"},
                             tools.Access(ingress), ("1", "1", "5"), {}, "session")
    assert result == ("refused", "picture_local_only")


def test_a_channel_is_a_link_a_handle_or_a_saved_name(monkeypatch):
    monkeypatch.setattr(pilot_bindings, "resolve", lambda owner, name: "saved" if (owner, name) == ("1", "Polaris") else None)
    for target in ("https://www.youtube.com/@demo", "youtube.com/@demo", "@demo", "«@demo»"):
        assert video_views.reference("1", target) == "https://www.youtube.com/@demo"
    assert video_views.reference("1", "Polaris") == "saved"
    assert video_views.reference("1", "https://example.com/@demo") is None and video_views.reference("1", None) is None


def test_the_model_gets_the_count_with_its_source(monkeypatch):
    from aegia_plugin.core import pilot_youtube

    video = pilot_youtube.Video("https://www.youtube.com/watch?v=abcdefghijk", "Demo", "UC", "42")
    monkeypatch.setattr(pilot_youtube, "select", lambda ref, title, _deadline: video if title in (None, "Demo") else None)
    read = lambda title=None, browser=False: asyncio.run(video_views.read("https://www.youtube.com/@demo", title, browser, {}))
    assert read() == {"title": "Demo", "views": "42", "url": video.url, "source": "youtube_feed"}
    assert read("Other") == "public_missing" and read(browser=True) == "browser_unavailable"


def test_the_reason_speaks_the_language_of_the_card(monkeypatch):
    monkeypatch.setattr(runtime, "get_language", lambda: "es")
    assert runtime._for_card("s").endswith("Español.")


def test_no_string_asks_for_a_russian_word():
    from agent import i18n_layers

    english = i18n_layers.parse_locale_file(language.SHIPPED / "en.yaml")
    assert {key: found for key, text in language.originals().items() if (found := language.problem("en", text, english.get(key, "")))} == {}


@pytest.mark.parametrize("text, foreign", [
    ("Delete the folder /tmp/x/старые черновики", True), ("Borra la carpeta «Черновики» por favor", True), ("この写真の背景を青にして", True),
    ("把背景改成蓝色", True), ("اجعل الخلفية زرقاء من فضلك", True), ("ok", False), ("yt-dlp", False), ("/tmp/a b", False), ("", False),
    ("Поставь whisper large v3 turbo", False), ("Удали /tmp/x/old folder", False), ("https://www.youtube.com/@demo", False)])
def test_the_answer_follows_the_owners_language(text, foreign):
    assert meaning.not_russian(text) is foreign
    it = tools.AgentTools(dict, None, None, None)
    it.current = lambda: (tools.Access(SimpleNamespace(text=text, forwarded=False, spoken=False)), None, None)
    hint = it.answer_in_kind()
    assert (hint is not None) is foreign
    if hint:  # the owner's own words are the sample: "not Russian" was once taken for an earlier Spanish
        assert "/tmp" not in hint["context"] and text.split()[0][:4] in hint["context"]
    talk = [{"role": "user", "content": "Führe das bitte noch einmal aus"}, {"role": "assistant", "content": "Fertig"}, {"role": "user", "content": [{}]}]
    back = it.answer_in_kind(conversation_history=talk)
    assert (back is not None) is (foreign or text.startswith(("Поставь", "Удали")))
    it.current = lambda: None  # a scheduled or background turn has no owner's words
    assert it.answer_in_kind() is None


@pytest.mark.parametrize("text, word", [("Да", "yes"), ("sí", "yes"), ("はい", "yes"), ("Nein.", "no"), ("لا", "no"), ("потом", None)])
@pytest.mark.parametrize("waiting, forwarded", [(True, False), (False, False), (True, True)])
def test_a_typed_word_answers_hermes_own_card(monkeypatch, text, word, waiting, forwarded):
    from approval import schedule_card
    from approval.slash_confirm import approval_input_words

    monkeypatch.setattr(schedule_card, "has_required_approval", lambda session: waiting and session == "session")
    event = SimpleNamespace(text=text, source=None, raw_message=SimpleNamespace(forward_origin=forwarded or None))
    directive = pilot.typed_answer(event, SimpleNamespace(_session_key_for_source=lambda _source: "session"))
    assert directive == ({"action": "rewrite", "text": word} if word and waiting and not forwarded else None)
    assert "yes" in approval_input_words("approve") and "no" in approval_input_words("deny")  # whatever language is set
